"""integrations/git：Gitea HTTP client 與記憶體假實作的行為。

HTTP client 以 httpx.MockTransport 模擬 Gitea API。

不需要任何服務。HTTP client 斷言：打的端點與內容、Agent token 的產生方式（受限帳號＋basic auth、
scope 只有 write:repository、write:issue）、錯誤對應，以及錯誤訊息不含管理 token。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable

import httpx
import pytest

from app.core.crypto import SecretCipher, SecretDecryptionError
from jb_one_git import (
    GitConflictError,
    GiteaClient,
    GiteaSettings,
    GitMergeBlockedError,
    GitNotFoundError,
    GitPermissionError,
    GitProtectedBranchError,
    GitUnavailableError,
    agent_username,
    build_git_client,
)
from jb_one_git.testing import FakeGitClient

ADMIN_TOKEN = "admin-token-value-0123456789abcdef"
REPO = "jb-one-apps/it_request_a1b2c3"


def _settings(**overrides: object) -> GiteaSettings:
    values: dict[str, object] = {
        "gitea_url": "http://gitea.test:3000/",
        "gitea_admin_token": ADMIN_TOKEN,
    }
    values.update(overrides)
    return GiteaSettings.model_validate(values)


Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> GiteaClient:
    return GiteaClient(_settings(), transport=httpx.MockTransport(handler))


def _repo_json(name: str = "it_request_a1b2c3") -> dict[str, object]:
    return {
        "full_name": f"jb-one-apps/{name}",
        "name": name,
        "owner": {"login": "jb-one-apps"},
        "default_branch": "main",
        "clone_url": f"http://gitea.test:3000/jb-one-apps/{name}.git",
        "html_url": f"http://gitea.test:3000/jb-one-apps/{name}",
    }


# ---- 設定 ----


def test_settings_unconfigured_builds_no_client() -> None:
    settings = GiteaSettings.model_validate({"gitea_url": "", "gitea_admin_token": " "})
    assert settings.configured is False
    assert build_git_client(settings) is None
    configured = _settings()
    assert configured.gitea_url == "http://gitea.test:3000"
    assert ADMIN_TOKEN not in repr(configured)


def test_agent_username_fits_gitea_limit() -> None:
    assert agent_username("it_request_a1b2c3") == "app-it_request_a1b2c3"
    long = agent_username("a" * 40)
    assert len(long) <= 40
    assert long != agent_username("a" * 39 + "b")


# ---- HTTP 實作 ----


async def test_create_repo_creates_org_when_missing_and_is_idempotent() -> None:
    calls: list[tuple[str, str]] = []
    existing: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers["Authorization"] == f"token {ADMIN_TOKEN}"
        path = request.url.path
        if request.method == "GET" and path == "/api/v1/orgs/jb-one-apps":
            return httpx.Response(200 if existing else 404, json={})
        if request.method == "POST" and path == "/api/v1/orgs":
            existing.add("org")
            return httpx.Response(201, json={})
        if request.method == "POST" and path == "/api/v1/orgs/jb-one-apps/repos":
            body = json.loads(request.content)
            assert body["private"] is True and body["auto_init"] is True
            assert body["default_branch"] == "main"
            if body["name"] in existing:
                return httpx.Response(409, json={"message": "repository already exists"})
            existing.add(body["name"])
            return httpx.Response(201, json=_repo_json(body["name"]))
        if request.method == "GET" and path == f"/api/v1/repos/{REPO}":
            return httpx.Response(200, json=_repo_json())
        return httpx.Response(500)

    client = _client(handler)
    first = await client.create_repo("it_request_a1b2c3")
    second = await client.create_repo("it_request_a1b2c3")
    await client.aclose()

    assert first == second
    assert first.full_name == REPO and first.default_branch == "main"
    assert ("POST", "/api/v1/orgs") in calls
    assert calls.count(("POST", "/api/v1/orgs")) == 1


async def test_protect_branch_creates_then_updates_rule() -> None:
    rules: dict[str, dict[str, object]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        prefix = f"/api/v1/repos/{REPO}/branch_protections"
        if request.method == "GET" and request.url.path == f"{prefix}/main":
            return httpx.Response(200, json=rules["main"]) if rules else httpx.Response(404)
        if request.method == "POST" and request.url.path == prefix:
            body = json.loads(request.content)
            rules["main"] = body
            return httpx.Response(201, json=body)
        if request.method == "PATCH" and request.url.path == f"{prefix}/main":
            rules["main"].update(json.loads(request.content))
            return httpx.Response(200, json=rules["main"])
        return httpx.Response(500)

    client = _client(handler)
    created = await client.protect_branch(REPO, "main", required_status_contexts=["jb-one/checks"])
    updated = await client.protect_branch(REPO, "main", required_status_contexts=["a", "b"])
    await client.aclose()

    assert created.push_enabled is False
    assert created.status_check_enabled is True
    assert created.required_status_contexts == ("jb-one/checks",)
    assert rules["main"]["rule_name"] == "main"
    assert updated.required_status_contexts == ("a", "b")


async def test_create_repo_token_uses_restricted_agent_account_and_basic_auth() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        username = "app-it_request_a1b2c3"
        if request.method == "GET" and path == f"/api/v1/users/{username}":
            return httpx.Response(404)
        if request.method == "POST" and path == "/api/v1/admin/users":
            body = json.loads(request.content)
            seen["user"] = body
            return httpx.Response(201, json={"login": username})
        if request.method == "PUT" and path == f"/api/v1/repos/{REPO}/collaborators/{username}":
            seen["collaborator"] = json.loads(request.content)
            return httpx.Response(204)
        if request.method == "GET" and path == f"/api/v1/users/{username}/tokens":
            return httpx.Response(200, json=[])
        if request.method == "POST" and path == f"/api/v1/users/{username}/tokens":
            seen["token_auth"] = request.headers["Authorization"]
            seen["token_body"] = json.loads(request.content)
            return httpx.Response(201, json={"sha1": "agent-token-xyz", "name": "n"})
        return httpx.Response(500)

    client = _client(handler)
    token = await client.create_repo_token(REPO)
    await client.aclose()

    user = seen["user"]
    assert isinstance(user, dict)
    assert user["restricted"] is True and user["must_change_password"] is False
    assert user["full_name"] == f"jb-one Agent：{REPO}"
    assert seen["collaborator"] == {"permission": "write"}
    auth = str(seen["token_auth"])
    assert auth.startswith("Basic ")
    decoded = base64.b64decode(auth.removeprefix("Basic ")).decode()
    assert decoded == f"app-it_request_a1b2c3:{user['password']}"
    assert ADMIN_TOKEN not in auth
    token_body = seen["token_body"]
    assert isinstance(token_body, dict)
    assert token_body["scopes"] == ["write:repository", "write:issue"]
    assert token.token == "agent-token-xyz"
    assert token.username == "app-it_request_a1b2c3"
    assert "agent-token-xyz" not in repr(token)


async def test_existing_agent_account_gets_new_token_and_old_tokens_revoked() -> None:
    username = "app-it_request_a1b2c3"
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((request.method, path))
        if request.method == "GET" and path == f"/api/v1/users/{username}":
            return httpx.Response(
                200, json={"login": username, "full_name": f"jb-one Agent：{REPO}"}
            )
        if request.method == "PATCH" and path == f"/api/v1/admin/users/{username}":
            return httpx.Response(200, json={"login": username})
        if request.method == "PUT" and path.endswith(f"/collaborators/{username}"):
            return httpx.Response(204)
        if request.method == "GET" and path == f"/api/v1/users/{username}/tokens":
            assert request.headers["Authorization"].startswith("Basic ")
            return httpx.Response(
                200,
                json=[
                    {"id": 7, "name": "jb-one-agent-20261201000000-aaaaaa"},
                    {"id": 8, "name": "personal"},
                ],
            )
        if request.method == "DELETE" and path == f"/api/v1/users/{username}/tokens/7":
            return httpx.Response(204)
        if request.method == "POST" and path == f"/api/v1/users/{username}/tokens":
            return httpx.Response(201, json={"sha1": "agent-token-new"})
        return httpx.Response(500)

    client = _client(handler)
    token = await client.create_repo_token(REPO)
    await client.aclose()

    assert token.token == "agent-token-new"
    assert ("DELETE", f"/api/v1/users/{username}/tokens/7") in calls
    assert ("DELETE", f"/api/v1/users/{username}/tokens/8") not in calls
    assert ("POST", "/api/v1/admin/users") not in calls


async def test_existing_account_not_created_by_platform_is_left_alone() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/users/app-it_request_a1b2c3":
            return httpx.Response(200, json={"login": "app-it_request_a1b2c3", "full_name": "某人"})
        return httpx.Response(500)

    client = _client(handler)
    with pytest.raises(GitConflictError):
        await client.create_repo_token(REPO)
    await client.aclose()


async def test_non_gitea_response_is_reported_as_unavailable() -> None:
    """GITEA_URL 指到會回 200 HTML 的反向代理：不能變成 500，要丟 GitUnavailableError。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})

    client = _client(handler)
    with pytest.raises(GitUnavailableError) as info:
        await client.create_repo("x_repo")
    with pytest.raises(GitUnavailableError):
        await client.open_pr(REPO, head="feature", title="t")
    await client.aclose()
    assert "GITEA_URL" in str(info.value)


async def test_commit_files_creates_branch_and_maps_operations() -> None:
    posted: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/api/v1/repos/{REPO}/branches/feature":
            return httpx.Response(404)
        if path == f"/api/v1/repos/{REPO}/contents/README.md":
            return httpx.Response(200, json={"sha": "old-sha"})
        if path == f"/api/v1/repos/{REPO}/contents/svc/app.py":
            return httpx.Response(404)
        if request.method == "POST" and path == f"/api/v1/repos/{REPO}/contents":
            posted.update(json.loads(request.content))
            return httpx.Response(201, json={"commit": {"sha": "new-sha"}})
        return httpx.Response(500)

    client = _client(handler)
    commit = await client.commit_files(
        REPO, "feature", {"README.md": "# hi\n", "svc/app.py": "print(1)\n"}, "add service"
    )
    await client.aclose()

    assert commit.sha == "new-sha" and commit.branch == "feature"
    assert posted["branch"] == "main" and posted["new_branch"] == "feature"
    files = posted["files"]
    assert isinstance(files, list)
    operations = {item["path"]: item for item in files}
    assert operations["README.md"]["operation"] == "update"
    assert operations["README.md"]["sha"] == "old-sha"
    assert operations["svc/app.py"]["operation"] == "create"
    assert base64.b64decode(operations["svc/app.py"]["content"]).decode() == "print(1)\n"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (500, GitUnavailableError),
        (503, GitUnavailableError),
        (401, GitPermissionError),
        (403, GitPermissionError),
        (404, GitNotFoundError),
        (405, GitMergeBlockedError),
        (409, GitConflictError),
        (422, GitConflictError),
    ],
)
async def test_http_errors_are_mapped(status: int, error: type[Exception]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"message": f"boom {status}"})

    client = _client(handler)
    with pytest.raises(error) as info:
        await client.merge_pr(REPO, 1)
    await client.aclose()
    assert ADMIN_TOKEN not in str(info.value)


async def test_connection_errors_and_timeouts_are_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    for handler in (refuse, slow):
        client = _client(handler)
        with pytest.raises(GitUnavailableError) as info:
            await client.create_repo("x_repo")
        await client.aclose()
        assert ADMIN_TOKEN not in str(info.value)


# ---- 假實作 ----


async def test_fake_enforces_branch_protection_and_status_checks() -> None:
    fake = FakeGitClient()
    info = await fake.create_repo("demo_app")
    await fake.protect_branch(info.full_name, "main", required_status_contexts=["jb-one/checks"])

    with pytest.raises(GitProtectedBranchError):
        await fake.commit_files(info.full_name, "main", {"a.txt": "x"}, "direct push")

    commit = await fake.commit_files(info.full_name, "feature", {"svc/app.py": "v1\n"}, "add")
    tree = {entry.path for entry in await fake.get_tree(info.full_name, "feature")}
    assert {"README.md", "svc", "svc/app.py"} <= tree
    pull = await fake.open_pr(info.full_name, head="feature", title="新增服務")
    assert "+v1" in await fake.get_diff(info.full_name, pull.number)
    await fake.comment_pr(info.full_name, pull.number, "請補測試")

    with pytest.raises(GitMergeBlockedError):
        await fake.merge_pr(info.full_name, pull.number)
    await fake.set_status(info.full_name, commit.sha, "failure", context="jb-one/checks")
    with pytest.raises(GitMergeBlockedError):
        await fake.merge_pr(info.full_name, pull.number)
    await fake.set_status(info.full_name, commit.sha, "success", context="jb-one/checks")
    merged = await fake.merge_pr(info.full_name, pull.number)

    assert merged.merged is True and merged.merge_commit_sha
    assert await fake.read_file(info.full_name, "svc/app.py") == "v1\n"
    with pytest.raises(GitNotFoundError):
        await fake.read_file(info.full_name, "missing.txt")


async def test_fake_failure_injection() -> None:
    fake = FakeGitClient()
    fake.fail("create_repo", times=2)
    for _ in range(2):
        with pytest.raises(GitUnavailableError):
            await fake.create_repo("flaky")
    assert (await fake.create_repo("flaky")).full_name == "jb-one-apps/flaky"
    first = await fake.create_repo_token("jb-one-apps/flaky")
    token = await fake.create_repo_token("jb-one-apps/flaky")
    assert fake.all_tokens() == [token.token]
    assert first.token not in fake.all_tokens()


# ---- 平台秘密加密 ----


def test_secret_cipher_round_trip_and_wrong_key() -> None:
    cipher = SecretCipher("k" * 40)
    ciphertext = cipher.encrypt("agent-token-xyz")
    assert "agent-token-xyz" not in ciphertext
    assert cipher.decrypt(ciphertext) == "agent-token-xyz"
    assert SecretCipher("k" * 40).decrypt(ciphertext) == "agent-token-xyz"
    with pytest.raises(SecretDecryptionError):
        SecretCipher("z" * 40).decrypt(ciphertext)
    with pytest.raises(SecretDecryptionError):
        cipher.decrypt("not-a-fernet-token")
    assert "k" * 40 not in repr(cipher)


async def test_resolve_ref_branch_then_commit_and_not_found() -> None:
    """P4-c #51：分支名稱 → head sha；不是分支時當 commit sha 查；都找不到丟 GitNotFoundError。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        path = request.url.path
        if path.endswith("/branches/feature%2Fx") or path.endswith("/branches/feature/x"):
            return httpx.Response(200, json={"name": "feature/x", "commit": {"id": "a" * 40}})
        if "/branches/" in path:
            return httpx.Response(404, json={"message": "branch not found"})
        if path.endswith(f"/git/commits/{'b' * 40}"):
            return httpx.Response(200, json={"sha": "b" * 40})
        return httpx.Response(404, json={"message": "not found"})

    client = _client(handler)
    assert await client.resolve_ref(REPO, "feature/x") == "a" * 40
    assert await client.resolve_ref(REPO, "b" * 40) == "b" * 40
    with pytest.raises(GitNotFoundError):
        await client.resolve_ref(REPO, "missing")
    await client.aclose()
    assert any("/git/commits/" in path for path in seen)


async def test_fake_accepts_commit_sha_as_ref() -> None:
    fake = FakeGitClient()
    info = await fake.create_repo("demo")
    first = await fake.commit_files(info.full_name, "feature/a", {"a.txt": "1"}, "one")
    await fake.commit_files(info.full_name, "feature/a", {"a.txt": "2"}, "two")
    assert await fake.resolve_ref(info.full_name, "feature/a") != first.sha
    assert await fake.resolve_ref(info.full_name, first.sha) == first.sha
    assert await fake.read_file(info.full_name, "a.txt", first.sha) == "1"
    assert await fake.read_file(info.full_name, "a.txt", "feature/a") == "2"
    assert {e.path for e in await fake.get_tree(info.full_name, first.sha)} == {
        "README.md",
        "a.txt",
    }
    with pytest.raises(GitNotFoundError):
        await fake.resolve_ref(info.full_name, "nope")
