"""內部 registry（程式碼服務的 image）的每日備份與還原演練（#159）。

volume `registry-data` 放程式碼服務的正式 image；`app_versions` 以 digest 鎖定，重新建置出來的
digest 不同，遺失後不能直接補回。由 compose 服務 `registry-backup-worker` 執行：它**唯讀**掛載
`registry-data`（`REGISTRY_DATA_DIR`），只消費 `registry-backup` 佇列。每天在平台資料庫備份之後
由 ops-worker 準備 `<BACKUP_DIR>/registry/`（`prepare_registry_dir`）並派工：

- 打包整個儲存區（`docker/registry/v2` 的 `repositories` 與 `blobs`）成
  `<BACKUP_DIR>/registry/jb-one-registry-<UTC 時間>.tar`（image layer 本身已壓縮，不再 gzip；
  先寫 `.partial`，成功才改名）。不打包上傳中的暫存 `_uploads`。
- **順序是 `repositories`（link 檔）先、`blobs` 後**：registry 先寫完 blob 才寫 link，所以打包期間
  有人 push，包進去的 link 一定有對應的 blob。
- 同目錄 `<檔名>.manifest.json` 記錄打包前 `app_versions` 引用的 `(repository, digest)`、其中打包時
  就已經不存在的（`missing`）、看不懂的引用（`unparsed`）。
- 保留最近 `REGISTRY_BACKUP_KEEP` 份（image 很大，用份數而不是天數）。

還原演練：把 tar 解到**空的**目錄（臨時 volume），再對臨時 registry 逐一 `HEAD` manifest 清單裡的
digest，並確認 manifest 引用的 config／layer blob 都在。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tarfile
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from jb_one_worker.backups.commands import BackupError

REGISTRY_SUBDIR = "registry"
REGISTRY_DIR_MODE = 0o2770  # setgid＋群組可寫：ops-worker 建、registry-backup-worker（gid 10001）寫
REGISTRY_PREFIX = "jb-one-registry-"
REGISTRY_SUFFIX = ".tar"
MANIFEST_SUFFIX = ".manifest.json"
PARTIAL_SUFFIX = ".partial"
MANIFEST_FORMAT = 1
STORAGE_ROOT = PurePosixPath("docker/registry/v2")
_PACK_ORDER = ("repositories", "blobs")
_SKIP_DIRS = ("_uploads",)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_REPOSITORY = re.compile(rf"^{_COMPONENT}(?:/{_COMPONENT})*$")
_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)


@dataclass(frozen=True, order=True)
class ImageRef:
    repository: str
    digest: str

    def __str__(self) -> str:
        return f"{self.repository}@{self.digest}"


def parse_image_reference(image: str) -> ImageRef | None:
    """`127.0.0.1:5001/jb-one-apps/crm/api@sha256:…` → repository 與 digest；看不懂回 None。"""
    name, separator, digest = image.partition("@")
    if not separator or not _DIGEST.match(digest):
        return None
    head, slash, tail = name.partition("/")
    if slash and ("." in head or ":" in head or head == "localhost"):
        name = tail  # 去掉 registry 主機
    return ImageRef(name, digest) if _REPOSITORY.match(name) else None


def references_from_services(
    services: Iterable[Mapping[str, Any]],
) -> tuple[list[ImageRef], list[str]]:
    """`app_versions.services` → 引用的 image（去重、排序）與看不懂的項目。"""
    refs: set[ImageRef] = set()
    unparsed: set[str] = set()
    for version in services:
        for name, entry in version.items():
            image = str(entry.get("image") or "") if isinstance(entry, Mapping) else ""
            ref = parse_image_reference(image)
            if ref is None:
                unparsed.add(image or f"服務 {name} 沒有 image")
            else:
                refs.add(ref)
    return sorted(refs), sorted(unparsed)


def registry_dir(backup_dir: Path) -> Path:
    """registry 備份的目錄（`<BACKUP_DIR>/registry`）。"""
    return backup_dir / REGISTRY_SUBDIR


def prepare_registry_dir(backup_dir: Path) -> Path:
    """ops-worker 在派工前建立 registry 備份目錄並設權限（已存在就只確認權限）。"""
    directory = registry_dir(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, REGISTRY_DIR_MODE)
    return directory


def registry_backup_filename(now: datetime) -> str:
    return f"{REGISTRY_PREFIX}{now.astimezone(UTC):%Y%m%dT%H%M%SZ}{REGISTRY_SUFFIX}"


def is_registry_backup_name(name: str) -> bool:
    return name.startswith(REGISTRY_PREFIX) and name.endswith(REGISTRY_SUFFIX)


def manifest_of(archive: Path) -> Path:
    return archive.with_name(archive.name + MANIFEST_SUFFIX)


@dataclass(frozen=True)
class RegistryBackupResult:
    location: str
    size_bytes: int
    files: int
    references: int
    missing: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


def _walk(data_dir: Path) -> Iterator[tuple[Path, str]]:
    def fail(error: OSError) -> None:
        raise error  # 讀不到的目錄不能默默略過，否則備份看起來成功卻缺檔

    for part in _PACK_ORDER:
        root = data_dir / STORAGE_ROOT / part
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, onerror=fail):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for name in sorted(filenames):
                path = Path(dirpath) / name
                yield path, path.relative_to(data_dir).as_posix()


def _stored(ref: ImageRef, names: set[str]) -> bool:
    hexdigest = ref.digest.partition(":")[2]
    link = (
        STORAGE_ROOT
        / "repositories"
        / ref.repository
        / "_manifests/revisions/sha256"
        / hexdigest
        / "link"
    )
    blob = STORAGE_ROOT / "blobs/sha256" / hexdigest[:2] / hexdigest / "data"
    return link.as_posix() in names and blob.as_posix() in names


def create_registry_backup(
    data_dir: Path,
    target: Path,
    references: list[ImageRef],
    *,
    unparsed: list[str] | None = None,
    now: datetime | None = None,
    cancel: threading.Event | None = None,
) -> RegistryBackupResult:
    """打包 registry 的儲存區到 `target`（完整路徑），並寫 manifest；失敗丟 `BackupError`。

    `references` 必須在呼叫**之前**查好（查的時候就引用到的 image 一定已經推送完成）。
    """

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise BackupError("registry 備份逾時，已中止（沒有留下備份檔）")

    if not data_dir.is_dir():
        raise BackupError(
            f"找不到 registry 資料目錄 {data_dir}"
            "（registry-backup-worker 要唯讀掛載 registry-data）"
        )
    moment = now or datetime.now(UTC)
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    names: set[str] = set()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(partial, "w") as archive:
            for path, relative in _walk(data_dir):
                check_cancel()
                if path.is_symlink() or not path.is_file():
                    continue
                archive.add(path, arcname=relative, recursive=False)
                names.add(relative)
        check_cancel()
        partial.replace(target)
        size = target.stat().st_size
        missing = [str(ref) for ref in references if not _stored(ref, names)]
        manifest = {
            "format": MANIFEST_FORMAT,
            "kind": "registry",
            "created_at": moment.astimezone(UTC).isoformat(timespec="seconds"),
            "references": [{"repository": r.repository, "digest": r.digest} for r in references],
            "missing": missing,
            "unparsed": unparsed or [],
            "files": len(names),
            "size_bytes": size,
        }
        manifest_of(target).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except BackupError:
        partial.unlink(missing_ok=True)
        raise
    except (OSError, tarfile.TarError) as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"registry 備份失敗（{type(exc).__name__}）：{exc}") from None
    return RegistryBackupResult(
        str(target), size, len(names), len(references), missing, unparsed or []
    )


def prune_registry_backups(directory: Path, *, keep_count: int, keep: str) -> list[str]:
    """只留最近 `keep_count` 份（連同 manifest）；`keep` 永遠保留。回傳刪掉的檔名。"""
    if not directory.is_dir():
        return []
    archives = sorted(
        (p for p in directory.iterdir() if is_registry_backup_name(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    complete = [p for p in archives if manifest_of(p).is_file()]
    kept = {str(p) for p in complete[:keep_count]} | {keep}
    removed: list[str] = []
    for path in archives:
        if str(path) in kept:
            continue
        path.unlink(missing_ok=True)
        manifest_of(path).unlink(missing_ok=True)
        removed.append(path.name)
    return sorted(removed)


def latest_registry_backup(directory: Path) -> Path:
    if not directory.is_dir():
        raise BackupError(f"備份目錄不存在：{directory}")
    candidates = sorted(
        (p for p in directory.iterdir() if p.is_file() and is_registry_backup_name(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for path in candidates:
        if manifest_of(path).is_file():
            return path
    raise BackupError(f"{directory} 裡沒有可用的 registry 備份（需要 .tar 與對應的 manifest）")


# ---- 還原與演練 ----


def load_registry_manifest(archive: Path) -> dict[str, Any]:
    name = manifest_of(archive).name
    try:
        manifest = json.loads(manifest_of(archive).read_text(encoding="utf-8"))
        manifest["references"] = [
            ImageRef(str(r["repository"]), str(r["digest"])) for r in manifest["references"]
        ]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackupError(f"讀不到 registry 備份清單 {name}：{exc}") from None
    return dict(manifest)


def restore_registry_backup(archive: Path, data_dir: Path) -> float:
    """把備份解到空的目錄，回傳耗時（秒）；目標不是空的就拒絕（避免蓋掉真的 registry）。"""
    if data_dir.exists() and any(data_dir.iterdir()):
        raise BackupError(f"還原目標 {data_dir} 不是空的，拒絕還原")
    started = time.monotonic()
    try:
        with tarfile.open(archive, "r:") as tar:
            for member in tar:
                path = PurePosixPath(member.name)
                if ".." in path.parts or not path.is_relative_to(STORAGE_ROOT):
                    raise BackupError(f"備份檔含不合法的路徑：{member.name}")
                if not member.isfile():
                    raise BackupError(f"備份檔含不允許的檔案類型：{member.name}")
                source = tar.extractfile(member)
                if source is None:
                    continue
                destination = data_dir.joinpath(*path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source, destination.open("wb") as out:
                    shutil.copyfileobj(source, out)
    except (OSError, tarfile.TarError) as exc:
        raise BackupError(f"解開 registry 備份失敗（{type(exc).__name__}）：{exc}") from None
    return time.monotonic() - started


def _check_image(client: httpx.Client, ref: ImageRef) -> list[str]:
    """一個 image 缺什麼（空清單＝manifest 與它引用的 blob 都在）。"""
    problems: list[str] = []
    pending = [ref.digest]
    seen: set[str] = set()
    base = f"/v2/{ref.repository}"
    headers = {"Accept": _MANIFEST_TYPES}
    while pending:
        digest = pending.pop()
        if digest in seen:
            continue
        seen.add(digest)
        url = f"{base}/manifests/{digest}"
        head = client.head(url, headers=headers)
        if head.status_code != 200:
            problems.append(f"{ref.repository}@{digest}：manifest 不存在（{head.status_code}）")
            continue
        body = client.get(url, headers=headers).raise_for_status().json()
        pending += [str(child["digest"]) for child in body.get("manifests", [])]
        blobs = [body["config"]] if "config" in body else []
        for blob in blobs + body.get("layers", []):
            status = client.head(f"{base}/blobs/{blob['digest']}").status_code
            if status != 200:
                problems.append(f"{ref}：缺少 blob {blob['digest']}（{status}）")
    return problems


def verify_registry(url: str, references: list[ImageRef]) -> list[str]:
    """對 `url` 的 registry 逐一確認引用的 image 都在；回傳缺少的項目。"""
    try:
        with httpx.Client(base_url=url, timeout=30, follow_redirects=True) as client:
            return [problem for ref in references for problem in _check_image(client, ref)]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise BackupError(f"查詢 registry 失敗（{type(exc).__name__}）：{exc}") from None


def render_registry_report(
    archive: Path,
    manifest: dict[str, Any],
    problems: list[str],
    *,
    restore_seconds: float | None,
    now: datetime,
) -> tuple[str, bool]:
    """回傳（Markdown 報告, 是否通過）。"""
    unparsed = [str(item) for item in manifest.get("unparsed", [])]
    passed = not problems and not unparsed
    elapsed = "未解開（只驗證）" if restore_seconds is None else f"{restore_seconds:.1f} 秒"
    count = len(manifest["references"])
    lines = [
        "# registry 還原演練報告",
        "",
        f"- 執行時間：{now.astimezone(UTC).isoformat(timespec='seconds')}",
        f"- 備份檔：{archive.name}（{manifest.get('size_bytes', '不明')} bytes）",
        f"- 備份時間：{manifest.get('created_at', '不明')}",
        f"- 解開耗時：{elapsed}",
        f"- `app_versions` 引用的 image（備份當下）：{count} 個",
        f"- 結果：**{'通過' if passed else '不通過'}**",
    ]
    if not count:
        lines.append("- 備份當下沒有任何版本引用 image，沒有可比對的 digest")
    lines += [f"- 缺少：{problem}" for problem in problems]
    lines += [f"- 看不懂的 image 引用（沒有比對）：{item}" for item in unparsed]
    return "\n".join(lines) + "\n", passed
