"""版本比較的兩個核心（P4-f #54）：兩個 commit 之間的檔案差異、DSL 的 JSON 差異。不需要資料庫。"""

from __future__ import annotations

from app.services.version_compare import dsl_changes
from jb_one_git import diff_commits
from jb_one_git.testing import FakeGitClient


async def test_diff_commits_limits_to_service_directory() -> None:
    git = FakeGitClient()
    info = await git.create_repo("demo")
    first = await git.commit_files(
        info.full_name,
        "main",
        {"svc/a.py": "x = 1\n", "svc/b.py": "gone\n", "other/c.py": "c\n"},
        "v1",
    )
    second = await git.commit_files(
        info.full_name,
        "main",
        {"svc/a.py": "x = 2\n", "svc/b.py": None, "svc/new.py": "n\n", "other/c.py": "cc\n"},
        "v2",
    )
    diff = await diff_commits(git, info.full_name, first.sha, second.sha, prefix="svc")
    files = {f.path: f for f in diff.files}
    assert set(files) == {"svc/a.py", "svc/b.py", "svc/new.py"}
    assert files["svc/a.py"].status == "modified" and "+x = 2" in files["svc/a.py"].diff
    assert files["svc/b.py"].status == "deleted" and files["svc/new.py"].status == "added"
    assert not diff.truncated

    # 沒有舊版（第一個有程式碼的版本）：全部是新增；超過上限只列一部分並標 truncated
    initial = await diff_commits(git, info.full_name, None, second.sha, prefix="svc", max_files=1)
    assert [f.status for f in initial.files] == ["added"] and initial.truncated


def test_dsl_changes_reports_json_paths() -> None:
    before = {"app": {"name": "舊", "code": "x"}, "entities": [{"code": "a"}], "drop": 1}
    after = {"app": {"name": "新", "code": "x"}, "entities": [{"code": "a"}, {"code": "b"}]}
    changes = {(c.path, c.change) for c in dsl_changes(before, after)}
    assert changes == {
        ("$.app.name", "changed"),
        ("$.entities[1]", "added"),
        ("$.drop", "removed"),
    }
    assert dsl_changes(before, before) == []
