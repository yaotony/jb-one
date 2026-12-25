"""平台呼叫 n8n REST API（P6-b，#62）：建立、更新、啟用、停用、刪除 workflow。

- 走 n8n 的公開 API `/api/v1/workflows…`，header `X-N8N-API-KEY`（`N8N_API_KEY`，在 n8n 介面
  Settings › n8n API 建立）。client 共用 `n8n_proxy.n8n_client(app)`（base_url＝`N8N_INTERNAL_URL`，
  測試塞假的 n8n）。
- 失敗一律丟 `N8nApiError(step, status, summary)`；`summary` 給使用者看，只含 HTTP 狀態與 n8n 回應
  訊息前 200 字，**不含** API key 或請求內容。PUT 回 404（workflow 在 n8n 被刪了）丟
  `N8nWorkflowMissing`，呼叫端改成重新建立。
"""

from __future__ import annotations

from typing import Any

import httpx

API_KEY_HEADER = "X-N8N-API-KEY"
WORKFLOWS_PATH = "/api/v1/workflows"
_MESSAGE_LENGTH = 200


class N8nApiError(Exception):
    def __init__(self, step: str, status: int | None, summary: str) -> None:
        super().__init__(summary)
        self.step = step
        self.status = status
        self.summary = summary

    def detail(self) -> dict[str, Any]:
        return {"step": self.step, "status": self.status, "message": self.summary}


class N8nWorkflowMissing(N8nApiError):  # noqa: N818 - 規格定名
    """n8n 找不到這個 workflow（在 n8n 介面被刪掉了）。"""


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        text = str(body["message"])
    else:
        text = response.text
    return text.strip()[:_MESSAGE_LENGTH]


class N8nApi:
    def __init__(self, client: httpx.AsyncClient, api_key: str, timeout: float) -> None:
        self._client = client
        self._api_key = api_key
        self._timeout = timeout

    async def _request(
        self, step: str, method: str, path: str, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method,
                path,
                json=body,
                headers={API_KEY_HEADER: self._api_key, "Accept": "application/json"},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise N8nApiError(step, None, f"無法連線 n8n（{type(exc).__name__}）") from None
        if response.status_code >= 400:
            message = _message(response)
            summary = f"n8n 回應 HTTP {response.status_code}" + (f"：{message}" if message else "")
            error_type = N8nWorkflowMissing if response.status_code == 404 else N8nApiError
            raise error_type(step, response.status_code, summary)
        return response

    async def create_workflow(self, body: dict[str, Any]) -> str:
        response = await self._request("create", "POST", WORKFLOWS_PATH, body)
        try:
            workflow_id: object = response.json()["id"]
        except (ValueError, KeyError, TypeError):
            raise N8nApiError(
                "create", response.status_code, "n8n 的回應沒有 workflow id"
            ) from None
        return str(workflow_id)

    async def update_workflow(self, workflow_id: str, body: dict[str, Any]) -> None:
        await self._request("update", "PUT", f"{WORKFLOWS_PATH}/{workflow_id}", body)

    async def activate(self, workflow_id: str) -> None:
        await self._request("activate", "POST", f"{WORKFLOWS_PATH}/{workflow_id}/activate")

    async def deactivate(self, workflow_id: str) -> None:
        await self._request("deactivate", "POST", f"{WORKFLOWS_PATH}/{workflow_id}/deactivate")

    async def delete(self, workflow_id: str) -> None:
        await self._request("delete", "DELETE", f"{WORKFLOWS_PATH}/{workflow_id}")
