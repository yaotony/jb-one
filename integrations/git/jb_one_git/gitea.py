"""Gitea HTTP 實作（Gitea API v1）。

- 以管理員 token（`Authorization: token …`）呼叫；token 只放在 header，
  不出現在 URL、錯誤訊息或日誌。
- 錯誤對應：連線失敗／逾時／5xx → `GitUnavailableError`；401／403 → `GitPermissionError`；
  404 → `GitNotFoundError`；405（合併被擋）→ `GitMergeBlockedError`；409／422 → `GitConflictError`；
  其他 4xx → `GitRequestError`。訊息只取 Gitea 回應的 `message` 前 200 字。
- 回應不是預期格式（例如 GITEA_URL 指到回 HTML 的反向代理）時一律丟 `GitUnavailableError`
  （`_guard`）。
- Agent token：每個 repo 建一個受限（restricted）帳號、加為 write 協作者，再以該帳號的
  basic auth 產生 `write:repository`、`write:issue` scope 的 token
  （Gitea 規定建立 token 必須用帳密）。
  帳號密碼每次隨機產生、只存在這次呼叫的記憶體裡。產生新 token 前先撤銷同帳號先前的 Agent token；
  帳號已存在時以 full_name 標記確認是平台建立的才重設密碼。
"""

from __future__ import annotations

import base64
import functools
import hashlib
import secrets
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from jb_one_git.errors import (
    GitConflictError,
    GitError,
    GitMergeBlockedError,
    GitNotFoundError,
    GitPermissionError,
    GitRequestError,
    GitUnavailableError,
)
from jb_one_git.settings import GiteaSettings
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

# write:repository：讀寫 repo、開 PR；write:issue：PR 留言（Gitea 把 PR 留言算在 issue）。
# 帳號是 restricted 且只被加為這個 repo 的協作者，所以兩個 scope 實際上都只對這個 repo 有效。
AGENT_TOKEN_SCOPES = ("write:repository", "write:issue")
AGENT_TOKEN_PREFIX = "jb-one-agent-"  # noqa: S105 - token 名稱前綴，不是密碼
# Agent 帳號的 full_name 標記：重設密碼前用它確認帳號是平台建立的
AGENT_FULL_NAME_PREFIX = "jb-one Agent："
_MAX_USERNAME = 40
_TREE_PAGE_SIZE = 1000


def agent_username(repo_name: str) -> str:
    """repo 專屬 Agent 帳號名稱：`app-<repo>`，超過 Gitea 的 40 字上限時截斷並加雜湊。"""
    candidate = f"app-{repo_name}"
    if len(candidate) <= _MAX_USERNAME:
        return candidate
    digest = hashlib.sha256(repo_name.encode()).hexdigest()[:8]
    return f"app-{repo_name[: _MAX_USERNAME - 4 - 9]}-{digest}"


def _split(repo: str) -> tuple[str, str]:
    owner, _, name = repo.partition("/")
    if not owner or not name or "/" in name:
        raise GitRequestError(f"repo 格式應為 owner/name：{repo}")
    return owner, name


def _path(*parts: str) -> str:
    return "/".join(quote(part, safe="") for part in parts)


def _file_path(path: str) -> str:
    return quote(path.strip("/"), safe="/")


def _gitea_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        message = body.get("message")
        if isinstance(message, str):
            return message[:200]
    return ""


def _error_for(response: httpx.Response, action: str) -> GitError:
    status = response.status_code
    detail = _gitea_message(response)
    message = f"Gitea {action}失敗（HTTP {status}）" + (f"：{detail}" if detail else "")
    if status >= 500:
        return GitUnavailableError(message, status_code=status)
    if status in (401, 403):
        return GitPermissionError(message, status_code=status)
    if status == 404:
        return GitNotFoundError(message, status_code=status)
    if status == 405:
        return GitMergeBlockedError(message, status_code=status)
    if status in (409, 422):
        return GitConflictError(message, status_code=status)
    return GitRequestError(message, status_code=status)


def _guard[**P, R](
    func: Callable[P, Coroutine[Any, Any, R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """公開方法的最後一道防線：回應不是預期格式（不是 JSON、缺欄位）或其他 httpx 錯誤，
    一律轉成 `GitUnavailableError`，呼叫端只需要處理 `GitError`。訊息只有例外類別名稱。"""

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await func(*args, **kwargs)
        except GitError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError) as exc:
            raise GitUnavailableError(
                f"Gitea 回應格式不正確或無法處理（{type(exc).__name__}），"
                "請確認 GITEA_URL 指向 Gitea 的 API"
            ) from None

    return wrapper


def _repo_info(body: dict[str, Any]) -> RepoInfo:
    return RepoInfo(
        full_name=body["full_name"],
        owner=body["owner"]["login"],
        name=body["name"],
        default_branch=body.get("default_branch") or "main",
        clone_url=body.get("clone_url") or "",
        html_url=body.get("html_url") or "",
    )


def _pull(body: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=int(body["number"]),
        title=body.get("title") or "",
        head=body["head"]["ref"],
        base=body["base"]["ref"],
        head_sha=body["head"].get("sha") or "",
        state="closed" if body.get("state") == "closed" else "open",
        merged=bool(body.get("merged")),
        merge_commit_sha=body.get("merge_commit_sha") or None,
        html_url=body.get("html_url") or "",
    )


class GiteaClient:
    """`GitClient` 的 HTTP 實作。`transport` 只給測試換掉網路層。"""

    def __init__(
        self, settings: GiteaSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        if settings.gitea_url is None or settings.gitea_admin_token is None:
            raise ValueError("GITEA_URL 與 GITEA_ADMIN_TOKEN 都要設定才能建立 GiteaClient")
        self._settings = settings
        self._org = settings.gitea_org
        self._client = httpx.AsyncClient(
            base_url=f"{settings.gitea_url}/api/v1",
            headers={
                "Authorization": f"token {settings.gitea_admin_token.get_secret_value()}",
                "Accept": "application/json",
            },
            timeout=settings.gitea_timeout_seconds,
            transport=transport,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---- 低階 HTTP ----

    async def _send(
        self,
        method: str,
        url: str,
        action: str,
        *,
        json: Any = None,
        params: Mapping[str, Any] | None = None,
        auth: httpx.BasicAuth | None = None,
        allow: Sequence[int] = (),
    ) -> httpx.Response:
        try:
            # auth（Agent 帳號的 basic auth）會蓋掉預設的管理 token header
            response = await self._client.request(method, url, json=json, params=params, auth=auth)
        except httpx.TimeoutException:
            raise GitUnavailableError(f"Gitea {action}逾時") from None
        except httpx.TransportError:
            raise GitUnavailableError(f"連不上 Gitea（{action}）") from None
        except httpx.HTTPError:
            raise GitUnavailableError(f"呼叫 Gitea 失敗（{action}）") from None
        if response.status_code in allow or response.is_success:
            return response
        raise _error_for(response, action)

    async def _json(self, method: str, url: str, action: str, **kwargs: Any) -> Any:
        response = await self._send(method, url, action, **kwargs)
        return response.json() if response.content else None

    # ---- repo ----

    async def _ensure_org(self) -> None:
        response = await self._send(
            "GET", f"/orgs/{_path(self._org)}", "查詢 organization", allow=(404,)
        )
        if response.status_code != 404:
            return
        await self._send(
            "POST",
            "/orgs",
            "建立 organization",
            json={"username": self._org, "visibility": "private"},
            allow=(409, 422),
        )

    @_guard
    async def create_repo(self, name: str, *, description: str = "") -> RepoInfo:
        await self._ensure_org()
        response = await self._send(
            "POST",
            f"/orgs/{_path(self._org)}/repos",
            "建立 repo",
            json={
                "name": name,
                "description": description,
                "private": True,
                "auto_init": True,
                "default_branch": "main",
                "readme": "Default",
            },
            allow=(409,),
        )
        if response.status_code == 409:
            body = await self._json("GET", f"/repos/{_path(self._org, name)}", "查詢 repo")
            return _repo_info(body)
        return _repo_info(response.json())

    async def _branch_sha(self, owner: str, name: str, branch: str) -> str | None:
        response = await self._send(
            "GET", f"/repos/{_path(owner, name, 'branches', branch)}", "查詢分支", allow=(404,)
        )
        if response.status_code == 404:
            return None
        commit = response.json().get("commit") or {}
        sha = commit.get("id")
        return sha if isinstance(sha, str) else None

    @_guard
    async def get_tree(self, repo: str, ref: str = "main") -> list[TreeEntry]:
        owner, name = _split(repo)
        sha = await self._branch_sha(owner, name, ref) or ref
        entries: list[TreeEntry] = []
        page = 1
        while True:
            body = await self._json(
                "GET",
                f"/repos/{_path(owner, name, 'git', 'trees', sha)}",
                "讀取檔案樹",
                params={"recursive": "true", "per_page": _TREE_PAGE_SIZE, "page": page},
            )
            for item in body.get("tree") or []:
                entries.append(
                    TreeEntry(
                        path=item["path"],
                        type=item.get("type", "blob"),
                        sha=item.get("sha", ""),
                        size=int(item.get("size") or 0),
                    )
                )
            if not body.get("truncated"):
                return entries
            page += 1

    @_guard
    async def resolve_ref(self, repo: str, ref: str) -> str:
        owner, name = _split(repo)
        sha = await self._branch_sha(owner, name, ref)
        if sha is not None:
            return sha
        data = await self._json(
            "GET", f"/repos/{_path(owner, name, 'git', 'commits', ref)}", "查詢 commit"
        )
        return str(data["sha"])

    @_guard
    async def read_file(self, repo: str, path: str, ref: str = "main") -> str:
        owner, name = _split(repo)
        response = await self._send(
            "GET",
            f"/repos/{_path(owner, name)}/raw/{_file_path(path)}",
            "讀取檔案",
            params={"ref": ref},
        )
        return response.content.decode("utf-8")

    async def _file_sha(self, owner: str, name: str, path: str, ref: str) -> str | None:
        response = await self._send(
            "GET",
            f"/repos/{_path(owner, name)}/contents/{_file_path(path)}",
            "查詢檔案",
            params={"ref": ref},
            allow=(404,),
        )
        if response.status_code == 404:
            return None
        body = response.json()
        sha = body.get("sha") if isinstance(body, dict) else None
        return sha if isinstance(sha, str) else None

    @_guard
    async def commit_files(
        self,
        repo: str,
        branch: str,
        files: Mapping[str, str | None],
        message: str,
        *,
        base_branch: str = "main",
    ) -> CommitInfo:
        if not files:
            raise GitRequestError("commit 至少要有一個檔案")
        owner, name = _split(repo)
        exists = await self._branch_sha(owner, name, branch) is not None
        ref = branch if exists else base_branch
        operations: list[dict[str, Any]] = []
        for path, content in files.items():
            sha = await self._file_sha(owner, name, path, ref)
            if content is None:
                if sha is None:
                    raise GitNotFoundError(f"要刪除的檔案不存在：{path}")
                operations.append({"operation": "delete", "path": path, "sha": sha})
                continue
            encoded = base64.b64encode(content.encode("utf-8")).decode("ascii")
            operation: dict[str, Any] = {
                "operation": "update" if sha else "create",
                "path": path,
                "content": encoded,
            }
            if sha:
                operation["sha"] = sha
            operations.append(operation)
        payload: dict[str, Any] = {"message": message, "files": operations}
        if exists:
            payload["branch"] = branch
        else:
            payload["branch"] = base_branch
            payload["new_branch"] = branch
        body = await self._json(
            "POST", f"/repos/{_path(owner, name)}/contents", "寫入檔案", json=payload
        )
        commit = (body or {}).get("commit") or {}
        return CommitInfo(sha=commit.get("sha", ""), branch=branch)

    # ---- PR 與狀態 ----

    @_guard
    async def open_pr(
        self, repo: str, *, head: str, base: str = "main", title: str, body: str = ""
    ) -> PullRequest:
        owner, name = _split(repo)
        data = await self._json(
            "POST",
            f"/repos/{_path(owner, name)}/pulls",
            "開 PR",
            json={"head": head, "base": base, "title": title, "body": body},
        )
        return _pull(data)

    @_guard
    async def get_pr(self, repo: str, number: int) -> PullRequest:
        owner, name = _split(repo)
        data = await self._json("GET", f"/repos/{_path(owner, name)}/pulls/{number}", "查詢 PR")
        return _pull(data)

    @_guard
    async def get_diff(self, repo: str, number: int) -> str:
        owner, name = _split(repo)
        response = await self._send(
            "GET", f"/repos/{_path(owner, name)}/pulls/{number}.diff", "讀取 diff"
        )
        return response.text

    @_guard
    async def comment_pr(self, repo: str, number: int, body: str) -> int:
        owner, name = _split(repo)
        data = await self._json(
            "POST",
            f"/repos/{_path(owner, name)}/issues/{number}/comments",
            "留言",
            json={"body": body},
        )
        return int(data["id"])

    @_guard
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
        owner, name = _split(repo)
        payload: dict[str, Any] = {"Do": method, "delete_branch_after_merge": False}
        if message:
            payload["merge_message_field"] = message
        if force:
            # 管理者略過分支保護（Gitea 的 force_merge，需要 repo 管理權限）
            payload["force_merge"] = True
        if head_commit_id:
            # PR 的 head 已不是這個 commit 時 Gitea 回 409（避免合併閘門沒檢查過的 commit）
            payload["head_commit_id"] = head_commit_id
        await self._send(
            "POST", f"/repos/{_path(owner, name)}/pulls/{number}/merge", "合併 PR", json=payload
        )
        data = await self._json("GET", f"/repos/{_path(owner, name)}/pulls/{number}", "查詢 PR")
        return _pull(data)

    @_guard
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
        owner, name = _split(repo)
        payload: dict[str, Any] = {"state": state, "context": context, "description": description}
        if target_url:
            payload["target_url"] = target_url
        await self._send(
            "POST", f"/repos/{_path(owner, name, 'statuses', sha)}", "設定狀態檢查", json=payload
        )

    @_guard
    async def protect_branch(
        self, repo: str, branch: str = "main", *, required_status_contexts: Sequence[str] = ()
    ) -> BranchProtection:
        owner, name = _split(repo)
        contexts = list(required_status_contexts)
        rule: dict[str, Any] = {
            "enable_push": False,
            "enable_push_whitelist": False,
            "enable_status_check": bool(contexts),
            "status_check_contexts": contexts,
            "block_on_outdated_branch": True,
        }
        existing = await self._send(
            "GET",
            f"/repos/{_path(owner, name, 'branch_protections', branch)}",
            "查詢分支保護",
            allow=(404,),
        )
        if existing.status_code == 404:
            body = await self._json(
                "POST",
                f"/repos/{_path(owner, name)}/branch_protections",
                "設定分支保護",
                json={"rule_name": branch, "branch_name": branch, **rule},
            )
        else:
            body = await self._json(
                "PATCH",
                f"/repos/{_path(owner, name, 'branch_protections', branch)}",
                "更新分支保護",
                json=rule,
            )
        return BranchProtection(
            branch=branch,
            push_enabled=bool(body.get("enable_push")),
            status_check_enabled=bool(body.get("enable_status_check")),
            required_status_contexts=tuple(body.get("status_check_contexts") or ()),
        )

    # ---- Agent token ----

    @_guard
    async def create_repo_token(self, repo: str) -> RepoToken:
        owner, name = _split(repo)
        username = agent_username(name)
        full_name = f"{AGENT_FULL_NAME_PREFIX}{repo}"
        password = secrets.token_urlsafe(32)
        user = await self._send("GET", f"/users/{_path(username)}", "查詢 Agent 帳號", allow=(404,))
        if user.status_code == 404:
            await self._send(
                "POST",
                "/admin/users",
                "建立 Agent 帳號",
                json={
                    "username": username,
                    "full_name": full_name,
                    "email": f"{username}@{self._settings.gitea_agent_email_domain}",
                    "password": password,
                    "must_change_password": False,
                    "restricted": True,
                    "visibility": "private",
                    "send_notify": False,
                },
            )
        else:
            # 既有帳號（前一次重試建了一半）：確認是平台建立的，再重設成這次的隨機密碼
            # （才能用 basic auth 產 token）
            if user.json().get("full_name") != full_name:
                raise GitConflictError(
                    f"Gitea 已有同名帳號 {username}，但不是平台為 {repo} 建立的 Agent 帳號"
                )
            await self._send(
                "PATCH",
                f"/admin/users/{_path(username)}",
                "重設 Agent 帳號",
                json={
                    "login_name": username,
                    "source_id": 0,
                    "password": password,
                    "must_change_password": False,
                    "restricted": True,
                },
            )
        await self._send(
            "PUT",
            f"/repos/{_path(owner, name, 'collaborators', username)}",
            "加入 repo 協作者",
            json={"permission": "write"},
        )
        auth = httpx.BasicAuth(username, password)
        # 撤銷這個帳號先前產生的 Agent token（重試或逾時留下、平台沒存到的那些）
        existing = await self._json(
            "GET", f"/users/{_path(username)}/tokens", "列出 Agent token", auth=auth
        )
        for item in existing or []:
            if str(item.get("name", "")).startswith(AGENT_TOKEN_PREFIX):
                await self._send(
                    "DELETE",
                    f"/users/{_path(username)}/tokens/{item['id']}",
                    "撤銷舊的 Agent token",
                    auth=auth,
                    allow=(404,),
                )
        token_name = f"{AGENT_TOKEN_PREFIX}{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(3)}"
        body = await self._json(
            "POST",
            f"/users/{_path(username)}/tokens",
            "產生 Agent token",
            json={"name": token_name, "scopes": list(AGENT_TOKEN_SCOPES)},
            auth=auth,
        )
        token = (body or {}).get("sha1")
        if not isinstance(token, str) or not token:
            raise GitUnavailableError("Gitea 沒有回傳 token")
        return RepoToken(username=username, name=token_name, token=token, scopes=AGENT_TOKEN_SCOPES)
