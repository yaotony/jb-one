"""內部 registry 的每日備份與還原演練（#159）：`jb_one_worker.backups.registry`。

用暫存目錄模擬 registry 的儲存區（`docker/registry/v2` 的 link 檔與 blob），再起一個讀這個目錄的
本機 HTTP 伺服器扮演臨時 registry，不需要 Docker。
"""

from __future__ import annotations

import hashlib
import io
import json
import stat
import tarfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jb_one_worker.backups.__main__ import main
from jb_one_worker.backups.commands import BackupError
from jb_one_worker.backups.registry import (
    REGISTRY_DIR_MODE,
    ImageRef,
    create_registry_backup,
    manifest_of,
    prepare_registry_dir,
    prune_registry_backups,
    references_from_services,
    registry_backup_filename,
    registry_dir,
    restore_registry_backup,
)

NOW = datetime(2026, 12, 28, 2, 30, tzinfo=UTC)
REPO = "jb-one-apps/crm/api"


def _blob(data_dir: Path, content: bytes) -> str:
    hexdigest = hashlib.sha256(content).hexdigest()
    path = data_dir / "docker/registry/v2/blobs/sha256" / hexdigest[:2] / hexdigest / "data"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return f"sha256:{hexdigest}"


def _image(data_dir: Path, name: str) -> tuple[ImageRef, str]:
    """放一個 image（config、一層 layer、manifest 與 link），回傳引用與 layer digest。"""
    config = _blob(data_dir, f"config-{name}".encode())
    layer = _blob(data_dir, f"layer-{name}".encode())
    manifest = _blob(
        data_dir,
        json.dumps({"config": {"digest": config}, "layers": [{"digest": layer}]}).encode(),
    )
    link = (
        data_dir
        / "docker/registry/v2/repositories"
        / REPO
        / "_manifests/revisions/sha256"
        / manifest.partition(":")[2]
        / "link"
    )
    link.parent.mkdir(parents=True)
    link.write_text(manifest)
    upload = data_dir / "docker/registry/v2/repositories" / REPO / "_uploads/abc/data"
    upload.parent.mkdir(parents=True, exist_ok=True)
    upload.write_text("上傳中")
    return ImageRef(REPO, manifest), layer


@contextmanager
def _registry(data_dir: Path) -> Iterator[str]:
    """讀 `data_dir` 的最小 registry API（HEAD／GET manifest、HEAD blob）。"""

    def blob_path(digest: str) -> Path:
        hexdigest = digest.partition(":")[2]
        return data_dir / "docker/registry/v2/blobs/sha256" / hexdigest[:2] / hexdigest / "data"

    class Handler(BaseHTTPRequestHandler):
        def _serve(self, *, body: bool) -> None:
            repository, kind, digest = self.path.removeprefix("/v2/").rsplit("/", 2)
            link = (
                data_dir
                / "docker/registry/v2/repositories"
                / repository
                / "_manifests/revisions/sha256"
                / digest.partition(":")[2]
                / "link"
            )
            path = blob_path(digest)
            if not path.is_file() or (kind == "manifests" and not link.is_file()):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            content = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            if body:
                self.wfile.write(content)

        def do_HEAD(self) -> None:
            self._serve(body=False)

        def do_GET(self) -> None:
            self._serve(body=True)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _drill(backups: Path, target: Path, url: str, *extra: str) -> int:
    args = ["registry-drill", "--backup-dir", str(backups), "--data-dir", str(target)]
    return main([*args, "--url", url, *extra])


def _backup(tmp_path: Path, references: list[ImageRef], now: datetime = NOW) -> Path:
    backups = tmp_path / "backups"
    archive = registry_dir(backups) / registry_backup_filename(now)
    create_registry_backup(tmp_path / "data", archive, references, now=now)
    return archive


def test_references_come_from_app_version_services() -> None:
    digest = "sha256:" + "a" * 64
    other = "sha256:" + "b" * 64
    refs, unparsed = references_from_services(
        [
            {"api": {"image": f"127.0.0.1:5001/{REPO}@{digest}"}},
            {"api": {"image": f"127.0.0.1:5001/{REPO}@{digest}"}},
            {"web": {"image": f"registry.test:5000/x/web@{other}"}},
            {"bad": {"image_digest": digest}},
            {},
        ]
    )
    assert refs == [ImageRef(REPO, digest), ImageRef("x/web", other)]
    assert unparsed == ["服務 bad 沒有 image"]


def test_backup_and_drill_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ref, _ = _image(tmp_path / "data", "v1")
    archive = _backup(tmp_path, [ref])
    assert archive.name == "jb-one-registry-20261228T023000Z.tar"
    assert not archive.with_name(archive.name + ".partial").exists()
    manifest = json.loads(manifest_of(archive).read_text())
    assert manifest["references"] == [{"repository": REPO, "digest": ref.digest}]
    assert manifest["missing"] == []
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert not any("_uploads" in name for name in names)
    # link 先、blob 後：打包期間有人 push 也不會有指向不存在 blob 的 link
    kinds = [name.split("/")[3] for name in names]
    assert kinds == sorted(kinds, key=("repositories", "blobs").index)

    restored, report = tmp_path / "restored", tmp_path / "report.md"
    with _registry(restored) as url:
        assert _drill(tmp_path / "backups", restored, url, "--report", str(report)) == 0
        assert "**通過**" in capsys.readouterr().out
        assert report.read_text().startswith("# registry 還原演練報告")
        # 復原到正式 volume 之後的驗證：不解開，只查
        assert _drill(tmp_path / "backups", restored, url, "--verify-only") == 0
        # 目標不是空的就拒絕
        assert _drill(tmp_path / "backups", restored, url) == 2


def test_drill_fails_when_referenced_image_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref, _ = _image(tmp_path / "data", "v1")
    lost = ImageRef(REPO, "sha256:" + "f" * 64)
    archive = _backup(tmp_path, [ref, lost])
    assert json.loads(manifest_of(archive).read_text())["missing"] == [str(lost)]
    with _registry(tmp_path / "restored") as url:
        assert _drill(tmp_path / "backups", tmp_path / "restored", url) == 1
    out = capsys.readouterr().out
    assert "**不通過**" in out and f"{REPO}@{lost.digest}：manifest 不存在" in out


def test_drill_fails_when_layer_blob_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref, layer = _image(tmp_path / "data", "v1")
    hexdigest = layer.partition(":")[2]
    blobs = tmp_path / "data/docker/registry/v2/blobs/sha256"
    (blobs / hexdigest[:2] / hexdigest / "data").unlink()
    _backup(tmp_path, [ref])
    with _registry(tmp_path / "restored") as url:
        assert _drill(tmp_path / "backups", tmp_path / "restored", url) == 1
    assert f"缺少 blob {layer}" in capsys.readouterr().out


def test_drill_cannot_run_without_backup_or_registry(tmp_path: Path) -> None:
    assert _drill(tmp_path / "nothing", tmp_path / "r", "http://127.0.0.1:1") == 2
    ref, _ = _image(tmp_path / "data", "v1")
    _backup(tmp_path, [ref])
    assert _drill(tmp_path / "backups", tmp_path / "r", "http://127.0.0.1:1") == 2


def test_restore_command_extracts_and_rejects_path_traversal(tmp_path: Path) -> None:
    ref, _ = _image(tmp_path / "data", "v1")
    _backup(tmp_path, [ref])
    backups, target = str(tmp_path / "backups"), tmp_path / "real"
    assert main(["registry-restore", "--backup-dir", backups, "--data-dir", str(target)]) == 0
    assert (target / "docker/registry/v2/repositories" / REPO).is_dir()

    evil = tmp_path / registry_backup_filename(NOW)
    with tarfile.open(evil, "w") as tar:
        info = tarfile.TarInfo("docker/registry/v2/../../../../escape.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(BackupError, match="不合法的路徑"):
        restore_registry_backup(evil, tmp_path / "d")
    assert not (tmp_path / "escape.txt").exists()


def test_missing_data_dir_and_cancel_leave_no_files(tmp_path: Path) -> None:
    target = tmp_path / "x.tar"
    with pytest.raises(BackupError, match="找不到 registry 資料目錄"):
        create_registry_backup(tmp_path / "none", target, [])
    _image(tmp_path / "data", "v1")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BackupError, match="逾時"):
        create_registry_backup(tmp_path / "data", target, [], cancel=cancel)
    assert not target.exists() and not target.with_name("x.tar.partial").exists()


def test_prune_keeps_latest_n(tmp_path: Path) -> None:
    paths = [tmp_path / registry_backup_filename(NOW - timedelta(days=d)) for d in (3, 2, 1, 0)]
    for path in paths:
        path.write_text("x")
        manifest_of(path).write_text("{}")
    other = tmp_path / "jb-one-platform-20261201T000000Z.dump"
    other.write_text("x")
    removed = prune_registry_backups(tmp_path, keep_count=2, keep=str(paths[-1]))
    assert removed == [paths[0].name, paths[1].name]
    assert not paths[0].exists() and not manifest_of(paths[0]).exists()
    assert paths[2].exists() and paths[3].exists() and other.exists()


def test_prepare_registry_dir_sets_group_writable_setgid(tmp_path: Path) -> None:
    directory = prepare_registry_dir(tmp_path)
    assert directory == tmp_path / "registry"
    assert stat.S_IMODE(directory.stat().st_mode) == REGISTRY_DIR_MODE
    assert prepare_registry_dir(tmp_path) == directory
