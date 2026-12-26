"""記憶體版 Gitea（`GitClient` 的假實作），給 api、worker 測試注入；CI 不連真的 Gitea。

    fake = FakeGitClient()
    app.state.git_client = fake           # 注入 api（見 apps/api/tests/test_applications.py）
    fake.fail("create_repo")              # 下一次 create_repo 丟 GitUnavailableError
    fake.fail("protect_branch", times=None)  # 每次都失敗，直到 fake.recover()

模擬的規則與真的 Gitea 一致到平台會依賴的程度：
- `create_repo` 冪等（已存在回傳既有 repo），初始 commit 含 README.md，預設分支 main。
- 受保護分支（`protect_branch`）不能 `commit_files`（丟 `GitProtectedBranchError`）。
- `merge_pr` 要求 PR head commit 的每個必要狀態檢查都是 `success`，否則丟 `GitMergeBlockedError`。
- `create_repo_token` 每個 repo 一個 Agent 帳號（write 協作者），token 是隨機字串；
  產生新 token 時撤銷舊的（`repos[...].tokens` 只留有效的一把）。

`calls` 依序記錄每次呼叫的方法名稱；`repos[full_name]` 可直接檢查 repo 的內容與狀態。
"""

from __future__ import annotations

import difflib
import hashlib
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from jb_one_git.errors import (
    GitConflictError,
    GitError,
    GitMergeBlockedError,
    GitNotFoundError,
    GitProtectedBranchError,
    GitRequestError,
    GitUnavailableError,
)
from jb_one_git.gitea import AGENT_TOKEN_SCOPES, agent_username
from jb_one_git.types import (
    BranchProtection,
    CommitInfo,
    MergeMethod,
    PullRequest,
    RepoInfo,
    RepoToken,
    StatusState,
    TreeEntry,
)


def _sha(*parts: str) -> str:
    return hashlib.sha1("\x00".join(parts).encode(), usedforsecurity=False).hexdigest()


@dataclass
class FakeBranch:
    head: str
    files: dict[str, str]
    # 從哪個分支、哪個 commit 開出來（合併時用來判斷 head 刪了哪些檔）
    forked_from: dict[str, str] = field(default_factory=dict)


@dataclass
class FakePull:
    number: int
    title: str
    body: str
    head: str
    base: str
    state: str = "open"
    merged: bool = False
    merge_commit_sha: str | None = None
    comments: list[str] = field(default_factory=list)


@dataclass
class FakeRepo:
    info: RepoInfo
    branches: dict[str, FakeBranch]
    protections: dict[str, BranchProtection] = field(default_factory=dict)
    pulls: dict[int, FakePull] = field(default_factory=dict)
    statuses: dict[str, dict[str, StatusState]] = field(default_factory=dict)
    collaborators: dict[str, str] = field(default_factory=dict)
    tokens: list[RepoToken] = field(default_factory=list)
    commits: list[str] = field(default_factory=list)
    # commit sha → 當時的檔案快照（get_tree／read_file／resolve_ref 可用 sha 當 ref，與 Gitea 一致）
    snapshots: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class _Failure:
    error: GitError
    remaining: int | None  # None：一直失敗


class FakeGitClient:
    def __init__(self, org: str = "jb-one-apps") -> None:
        self.org = org
        self.repos: dict[str, FakeRepo] = {}
        self.calls: list[str] = []
        self._failures: dict[str, _Failure] = {}
        self._comment_id = 0
        self.token_count = 0  # 產生過幾把 token（含已撤銷的）
        self.merges: list[tuple[str, int, bool]] = []  # (repo, PR 編號, force)，依合併順序
        self.closed = False

    # ---- 測試控制 ----

    def fail(self, method: str, error: GitError | None = None, *, times: int | None = 1) -> None:
        """讓 `method` 接下來 `times` 次呼叫丟 `error`（預設 GitUnavailableError）。

        `times=None` 表示一直失敗，直到 `recover()`。
        """
        self._failures[method] = _Failure(
            error or GitUnavailableError("連不上 Gitea（假實作）"), times
        )

    def recover(self) -> None:
        self._failures.clear()

    def repo(self, full_name: str) -> FakeRepo:
        return self.repos[full_name]

    def all_tokens(self) -> list[str]:
        return [token.token for repo in self.repos.values() for token in repo.tokens]

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        failure = self._failures.get(method)
        if failure is None:
            return
        if failure.remaining is not None:
            failure.remaining -= 1
            if failure.remaining <= 0:
                del self._failures[method]
        raise failure.error

    def _get(self, repo: str) -> FakeRepo:
        found = self.repos.get(repo)
        if found is None:
            raise GitNotFoundError(f"找不到 repo：{repo}", status_code=404)
        return found

    @staticmethod
    def _branch(found: FakeRepo, ref: str) -> FakeBranch:
        branch = found.branches.get(ref)
        if branch is None:
            raise GitNotFoundError(f"找不到分支：{ref}", status_code=404)
        return branch

    @staticmethod
    def _files_at(found: FakeRepo, ref: str) -> dict[str, str]:
        """ref 是分支名稱或 commit sha（與 Gitea 的 get_tree／raw 一樣兩種都收）。"""
        branch = found.branches.get(ref)
        if branch is not None:
            return branch.files
        snapshot = found.snapshots.get(ref)
        if snapshot is None:
            raise GitNotFoundError(f"找不到分支或 commit：{ref}", status_code=404)
        return snapshot

    def _commit(self, found: FakeRepo, branch: FakeBranch, message: str) -> str:
        sha = _sha(found.info.full_name, branch.head, message, repr(sorted(branch.files.items())))
        branch.head = sha
        found.commits.append(sha)
        found.snapshots[sha] = dict(branch.files)
        return sha

    # ---- GitClient ----

    async def aclose(self) -> None:
        self.closed = True

    async def create_repo(self, name: str, *, description: str = "") -> RepoInfo:
        self._enter("create_repo")
        full_name = f"{self.org}/{name}"
        existing = self.repos.get(full_name)
        if existing is not None:
            return existing.info
        info = RepoInfo(
            full_name=full_name,
            owner=self.org,
            name=name,
            default_branch="main",
            clone_url=f"http://gitea.fake/{full_name}.git",
            html_url=f"http://gitea.fake/{full_name}",
        )
        main = FakeBranch(head="", files={"README.md": f"# {name}\n\n{description}\n"})
        found = FakeRepo(info=info, branches={"main": main})
        self._commit(found, main, "Initial commit")
        self.repos[full_name] = found
        return info

    async def get_tree(self, repo: str, ref: str = "main") -> list[TreeEntry]:
        self._enter("get_tree")
        files = self._files_at(self._get(repo), ref)
        directories: set[str] = set()
        entries: list[TreeEntry] = []
        for path, content in sorted(files.items()):
            parts = path.split("/")
            for depth in range(1, len(parts)):
                directories.add("/".join(parts[:depth]))
            entries.append(TreeEntry(path, "blob", _sha(content), len(content.encode())))
        entries.extend(TreeEntry(path, "tree", _sha(path)) for path in sorted(directories))
        return entries

    async def read_file(self, repo: str, path: str, ref: str = "main") -> str:
        self._enter("read_file")
        files = self._files_at(self._get(repo), ref)
        if path not in files:
            raise GitNotFoundError(f"找不到檔案：{path}", status_code=404)
        return files[path]

    async def resolve_ref(self, repo: str, ref: str) -> str:
        self._enter("resolve_ref")
        found = self._get(repo)
        branch = found.branches.get(ref)
        if branch is not None:
            return branch.head
        if ref in found.snapshots:
            return ref
        raise GitNotFoundError(f"找不到分支或 commit：{ref}", status_code=404)

    async def commit_files(
        self,
        repo: str,
        branch: str,
        files: Mapping[str, str | None],
        message: str,
        *,
        base_branch: str = "main",
    ) -> CommitInfo:
        self._enter("commit_files")
        if not files:
            raise GitRequestError("commit 至少要有一個檔案")
        found = self._get(repo)
        protection = found.protections.get(branch)
        if protection is not None and not protection.push_enabled:
            raise GitProtectedBranchError(f"分支 {branch} 受保護，不能直接寫入", status_code=403)
        target = found.branches.get(branch)
        if target is None:
            base = self._branch(found, base_branch)
            target = FakeBranch(
                head=base.head,
                files=dict(base.files),
                forked_from={"branch": base_branch, "sha": base.head},
            )
            found.branches[branch] = target
        for path, content in files.items():
            if content is None:
                if path not in target.files:
                    raise GitNotFoundError(f"要刪除的檔案不存在：{path}", status_code=404)
                del target.files[path]
            else:
                target.files[path] = content
        return CommitInfo(sha=self._commit(found, target, message), branch=branch)

    def _pull(self, found: FakeRepo, pull: FakePull) -> PullRequest:
        head = found.branches.get(pull.head)
        return PullRequest(
            number=pull.number,
            title=pull.title,
            head=pull.head,
            base=pull.base,
            head_sha=head.head if head else "",
            state="closed" if pull.state == "closed" else "open",
            merged=pull.merged,
            merge_commit_sha=pull.merge_commit_sha,
            html_url=f"{found.info.html_url}/pulls/{pull.number}",
        )

    async def open_pr(
        self, repo: str, *, head: str, base: str = "main", title: str, body: str = ""
    ) -> PullRequest:
        self._enter("open_pr")
        found = self._get(repo)
        self._branch(found, head)
        self._branch(found, base)
        if any(
            p.head == head and p.base == base and p.state == "open" for p in found.pulls.values()
        ):
            raise GitConflictError(f"{head} → {base} 已經有開啟中的 PR", status_code=409)
        number = len(found.pulls) + 1
        found.pulls[number] = FakePull(number, title, body, head, base)
        return self._pull(found, found.pulls[number])

    def _pull_or_404(self, found: FakeRepo, number: int) -> FakePull:
        pull = found.pulls.get(number)
        if pull is None:
            raise GitNotFoundError(f"找不到 PR #{number}", status_code=404)
        return pull

    async def get_pr(self, repo: str, number: int) -> PullRequest:
        self._enter("get_pr")
        found = self._get(repo)
        return self._pull(found, self._pull_or_404(found, number))

    async def get_diff(self, repo: str, number: int) -> str:
        self._enter("get_diff")
        found = self._get(repo)
        pull = self._pull_or_404(found, number)
        base = self._branch(found, pull.base).files
        head = self._branch(found, pull.head).files
        chunks: list[str] = []
        for path in sorted(set(base) | set(head)):
            if base.get(path) == head.get(path):
                continue
            chunks.extend(
                difflib.unified_diff(
                    (base.get(path) or "").splitlines(keepends=True),
                    (head.get(path) or "").splitlines(keepends=True),
                    fromfile=f"a/{path}" if path in base else "/dev/null",
                    tofile=f"b/{path}" if path in head else "/dev/null",
                )
            )
        return "".join(chunks)

    async def comment_pr(self, repo: str, number: int, body: str) -> int:
        self._enter("comment_pr")
        pull = self._pull_or_404(self._get(repo), number)
        pull.comments.append(body)
        self._comment_id += 1
        return self._comment_id

    async def merge_pr(
        self,
        repo: str,
        number: int,
        *,
        method: MergeMethod = "merge",
        message: str | None = None,
        force: bool = False,
        head_commit_id: str | None = None,
    ) -> PullRequest:
        self._enter("merge_pr")
        found = self._get(repo)
        pull = self._pull_or_404(found, number)
        if pull.state != "open":
            raise GitMergeBlockedError(f"PR #{number} 已關閉", status_code=405)
        head = self._branch(found, pull.head)
        base = self._branch(found, pull.base)
        if head_commit_id is not None and head.head != head_commit_id:
            raise GitConflictError(
                f"PR #{number} 的 head 已變更（{head.head[:12]}），沒有合併", status_code=409
            )
        protection = found.protections.get(pull.base)
        self.merges.append((repo, number, force))
        if protection is not None and protection.status_check_enabled and not force:
            states = found.statuses.get(head.head, {})
            pending = [
                ctx for ctx in protection.required_status_contexts if states.get(ctx) != "success"
            ]
            if pending:
                raise GitMergeBlockedError(
                    "必要的狀態檢查尚未通過：" + "、".join(pending), status_code=405
                )
        forked = found.branches.get(head.forked_from.get("branch", ""), None)
        deleted = set(forked.files) - set(head.files) if forked is not None else set()
        base.files.update(head.files)
        for path in deleted:
            base.files.pop(path, None)
        sha = self._commit(found, base, message or f"Merge pull request #{number} ({method})")
        pull.state = "closed"
        pull.merged = True
        pull.merge_commit_sha = sha
        return self._pull(found, pull)

    async def set_status(
        self,
        repo: str,
        sha: str,
        state: StatusState,
        *,
        context: str,
        description: str = "",
        target_url: str | None = None,
    ) -> None:
        self._enter("set_status")
        found = self._get(repo)
        if sha not in found.commits:
            raise GitNotFoundError(f"找不到 commit：{sha}", status_code=404)
        found.statuses.setdefault(sha, {})[context] = state

    async def protect_branch(
        self, repo: str, branch: str = "main", *, required_status_contexts: Sequence[str] = ()
    ) -> BranchProtection:
        self._enter("protect_branch")
        found = self._get(repo)
        self._branch(found, branch)
        contexts = tuple(required_status_contexts)
        protection = BranchProtection(
            branch=branch,
            push_enabled=False,
            status_check_enabled=bool(contexts),
            required_status_contexts=contexts,
        )
        found.protections[branch] = protection
        return protection

    async def create_repo_token(self, repo: str) -> RepoToken:
        self._enter("create_repo_token")
        found = self._get(repo)
        username = agent_username(found.info.name)
        found.collaborators[username] = "write"
        self.token_count += 1
        token = RepoToken(
            username=username,
            name=f"jb-one-agent-{self.token_count}",
            token=f"fake-gitea-token-{secrets.token_hex(20)}",
            scopes=AGENT_TOKEN_SCOPES,
        )
        # 和 HTTP 實作一樣：產生新 token 時撤銷同帳號先前的 token，所以 tokens 只有有效的那一把
        found.tokens = [token]
        return token
