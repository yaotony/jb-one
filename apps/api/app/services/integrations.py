"""外部連線管理（P6-d，#61）：建立、修改、刪除、測試、內部 resolve。

安全規則（這個檔案是憑證唯一的進出口）：
- 憑證只在三個地方以明文出現：建立／更新時的請求、測試連線時交給 prober、resolve 回應。
  回應、稽核、日誌、`last_test_message` 都不含憑證；資料庫只存密文與末 4 碼提示。
- 稽核 details 只放名稱、類型、改了哪些欄位名稱、是否換了憑證、末 4 碼提示、允許的 Project。
- 加密時把連線 ID 綁進 AAD，所以 `id` 在 Python 端先產生。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import ExternalConnection, ExternalConnectionProject, Project
from app.schemas.common import ErrorCode
from app.schemas.integrations import (
    ConfigInvalidError,
    ConnectionCreate,
    ConnectionItem,
    ConnectionTestResult,
    ConnectionUpdate,
    ResolvedConnection,
    secret_requirement,
    validate_config,
    validate_secret_value,
)
from app.services.audit import AuditRecorder
from app.services.integration_crypto import (
    CredentialCipher,
    CredentialDecryptError,
    credential_hint,
)
from app.services.integration_probe import ConnectionProber, scrub_probe_message

RESOURCE = "external_connection"
CREATED = "integration.connection_created"
UPDATED = "integration.connection_updated"
DELETED = "integration.connection_deleted"
TESTED = "integration.connection_tested"
RESOLVED = "integration.credential_resolved"
RESOLVE_DENIED = "integration.credential_resolve_denied"
_MESSAGE_MAX = 500
_NOT_FOUND = "找不到請求的資源"


def _validation(loc: list[str | int], msg: str) -> AppError:
    return AppError(
        422,
        ErrorCode.VALIDATION_ERROR,
        "請求資料驗證失敗",
        details=[{"loc": ["body", *loc], "msg": msg, "type": "value_error"}],
    )


def _not_found() -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, _NOT_FOUND)


def _duplicate_name() -> AppError:
    return AppError(409, ErrorCode.CONFLICT, "已有同名的連線（名稱不分大小寫）")


class IntegrationService:
    def __init__(
        self, session: AsyncSession, audit: AuditRecorder, cipher: CredentialCipher
    ) -> None:
        self._session = session
        self._audit = audit
        self._cipher = cipher

    # ---- 讀取 ----

    async def _project_ids(
        self, connection_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[uuid.UUID]]:
        grouped: dict[uuid.UUID, list[uuid.UUID]] = {cid: [] for cid in connection_ids}
        if not connection_ids:
            return grouped
        rows = await self._session.execute(
            select(ExternalConnectionProject.connection_id, ExternalConnectionProject.project_id)
            .where(ExternalConnectionProject.connection_id.in_(connection_ids))
            .order_by(ExternalConnectionProject.created_at, ExternalConnectionProject.project_id)
        )
        for connection_id, project_id in rows.all():
            grouped[connection_id].append(project_id)
        return grouped

    @staticmethod
    def _item(row: ExternalConnection, project_ids: list[uuid.UUID]) -> ConnectionItem:
        return ConnectionItem.model_validate(
            {
                "id": row.id,
                "name": row.name,
                "type": row.type,
                "status": row.status,
                "config": row.config,
                "credentials_set": row.encrypted_credentials is not None,
                "credential_hint": row.credential_hint,
                "allowed_project_ids": project_ids,
                "last_tested_at": row.last_tested_at,
                "last_test_ok": row.last_test_ok,
                "last_test_message": row.last_test_message,
                "created_by": row.created_by,
                "updated_by": row.updated_by,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
        )

    async def list_connections(
        self,
        *,
        type_: str | None = None,
        status: str | None = None,
        project_id: uuid.UUID | None = None,
    ) -> list[ConnectionItem]:
        query = select(ExternalConnection).order_by(
            func.lower(ExternalConnection.name), ExternalConnection.id
        )
        if type_ is not None:
            query = query.where(ExternalConnection.type == type_)
        if status is not None:
            query = query.where(ExternalConnection.status == status)
        if project_id is not None:
            query = query.where(
                ExternalConnection.id.in_(
                    select(ExternalConnectionProject.connection_id).where(
                        ExternalConnectionProject.project_id == project_id
                    )
                )
            )
        rows = list((await self._session.scalars(query)).all())
        projects = await self._project_ids([row.id for row in rows])
        return [self._item(row, projects[row.id]) for row in rows]

    async def _load(self, connection_id: uuid.UUID) -> ExternalConnection:
        row = await self._session.get(ExternalConnection, connection_id)
        if row is None:
            raise _not_found()
        return row

    async def get(self, connection_id: uuid.UUID) -> ConnectionItem:
        # populate_existing：寫入後 server_default／onupdate 的欄位要重新讀（session 不會自動過期）
        row = await self._session.get(ExternalConnection, connection_id, populate_existing=True)
        if row is None:
            raise _not_found()
        projects = await self._project_ids([row.id])
        return self._item(row, projects[row.id])

    # ---- 驗證輔助 ----

    @staticmethod
    def _validated_config(type_: str, config: dict[str, Any]) -> dict[str, Any]:
        try:
            return validate_config(type_, config)
        except ConfigInvalidError as exc:
            raise AppError(
                422, ErrorCode.VALIDATION_ERROR, "請求資料驗證失敗", details=exc.errors
            ) from None

    async def _ensure_projects_exist(self, project_ids: list[uuid.UUID]) -> None:
        if not project_ids:
            return
        found = set(
            (
                await self._session.scalars(select(Project.id).where(Project.id.in_(project_ids)))
            ).all()
        )
        missing = [str(pid) for pid in project_ids if pid not in found]
        if missing:
            raise _validation(["allowed_project_ids"], f"找不到這些 Project：{', '.join(missing)}")

    async def _ensure_name_free(self, name: str, *, except_id: uuid.UUID | None = None) -> None:
        query = select(ExternalConnection.id).where(
            func.lower(ExternalConnection.name) == name.lower()
        )
        if except_id is not None:
            query = query.where(ExternalConnection.id != except_id)
        if (await self._session.scalar(query)) is not None:
            raise _duplicate_name()

    @staticmethod
    def _check_secret(type_: str, secret: str) -> None:
        try:
            validate_secret_value(type_, secret)
        except ValueError as exc:
            raise _validation(["secret"], str(exc)) from None

    # ---- 寫入 ----

    async def create(self, payload: ConnectionCreate, actor_id: uuid.UUID) -> ConnectionItem:
        config = self._validated_config(payload.type, payload.config)
        requirement = secret_requirement(payload.type, config)
        secret = payload.secret.get_secret_value() if payload.secret is not None else None
        if requirement == "required" and secret is None:
            raise _validation(["secret"], "此連線設定需要憑證")
        if requirement == "forbidden" and secret is not None:
            raise _validation(["secret"], "此連線設定不需要憑證")
        if secret is not None:
            self._check_secret(payload.type, secret)
        await self._ensure_projects_exist(payload.allowed_project_ids)
        await self._ensure_name_free(payload.name)

        connection_id = uuid.uuid4()
        row = ExternalConnection(
            id=connection_id,
            name=payload.name,
            type=payload.type,
            config=config,
            status=payload.status,
            created_by=actor_id,
            updated_by=actor_id,
        )
        if secret is not None:
            row.encrypted_credentials = self._cipher.encrypt(
                {"secret": secret}, connection_id=connection_id
            )
            row.credential_hint = credential_hint(secret)
        self._session.add(row)
        await self._session.flush()
        for project_id in payload.allowed_project_ids:
            self._session.add(
                ExternalConnectionProject(connection_id=connection_id, project_id=project_id)
            )
        await self._commit_unique()
        await self._audit.record(
            CREATED,
            RESOURCE,
            connection_id,
            {
                "name": row.name,
                "type": row.type,
                "changes": ["name", "type", "config", "status", "allowed_project_ids"],
                "credential_rotated": secret is not None,
                "credential_hint": row.credential_hint,
                "allowed_project_ids": [str(pid) for pid in payload.allowed_project_ids],
            },
        )
        return await self.get(connection_id)

    async def _commit_unique(self) -> None:
        try:
            await self._session.commit()
        except IntegrityError:
            await self._session.rollback()
            raise _duplicate_name() from None

    async def update(
        self, connection_id: uuid.UUID, payload: ConnectionUpdate, actor_id: uuid.UUID
    ) -> ConnectionItem:
        row = await self._load(connection_id)
        values = payload.model_dump(exclude_unset=True, exclude_none=True)
        if not values:
            raise AppError(422, ErrorCode.VALIDATION_ERROR, "沒有要修改的欄位")

        changes: list[str] = []
        if "name" in values and values["name"] != row.name:
            await self._ensure_name_free(values["name"], except_id=row.id)
            row.name = values["name"]
            changes.append("name")
        if "status" in values and values["status"] != row.status:
            row.status = values["status"]
            changes.append("status")

        merged_config = row.config
        if "config" in values:
            merged_config = self._validated_config(row.type, values["config"])
            if merged_config != row.config:
                row.config = merged_config
                changes.append("config")

        new_secret = payload.secret.get_secret_value() if payload.secret is not None else None
        requirement = secret_requirement(row.type, merged_config)
        credential_rotated = False
        if requirement == "forbidden":
            if new_secret is not None:
                raise _validation(["secret"], "此連線設定不需要憑證")
            if row.encrypted_credentials is not None:
                row.encrypted_credentials = None
                row.credential_hint = None
                changes.append("credentials")
        else:
            if new_secret is not None:
                self._check_secret(row.type, new_secret)
                row.encrypted_credentials = self._cipher.encrypt(
                    {"secret": new_secret}, connection_id=row.id
                )
                row.credential_hint = credential_hint(new_secret)
                credential_rotated = True
                changes.append("credentials")
            elif requirement == "required" and row.encrypted_credentials is None:
                raise _validation(["secret"], "此連線設定需要憑證")

        project_ids = (await self._project_ids([row.id]))[row.id]
        if "allowed_project_ids" in values:
            wanted: list[uuid.UUID] = values["allowed_project_ids"]
            await self._ensure_projects_exist(wanted)
            if set(wanted) != set(project_ids):
                removed = set(project_ids) - set(wanted)
                if removed:
                    await self._session.execute(
                        delete(ExternalConnectionProject).where(
                            ExternalConnectionProject.connection_id == row.id,
                            ExternalConnectionProject.project_id.in_(removed),
                        )
                    )
                for project_id in wanted:
                    if project_id not in project_ids:
                        self._session.add(
                            ExternalConnectionProject(connection_id=row.id, project_id=project_id)
                        )
                project_ids = wanted
                changes.append("allowed_project_ids")

        if changes:
            row.updated_by = actor_id
            await self._commit_unique()
            await self._audit.record(
                UPDATED,
                RESOURCE,
                row.id,
                {
                    "name": row.name,
                    "type": row.type,
                    "changes": changes,
                    "credential_rotated": credential_rotated,
                    "credential_hint": row.credential_hint,
                    "allowed_project_ids": [str(pid) for pid in project_ids],
                },
            )
        else:
            await self._session.rollback()
        return await self.get(connection_id)

    async def delete(self, connection_id: uuid.UUID) -> None:
        row = await self._load(connection_id)
        project_ids = (await self._project_ids([row.id]))[row.id]
        details = {
            "name": row.name,
            "type": row.type,
            "changes": [],
            "credential_rotated": False,
            "credential_hint": row.credential_hint,
            "allowed_project_ids": [str(pid) for pid in project_ids],
        }
        await self._session.delete(row)
        await self._session.commit()
        await self._audit.record(DELETED, RESOURCE, connection_id, details)

    # ---- 測試連線 ----

    def _decrypt(self, row: ExternalConnection) -> str | None:
        if row.encrypted_credentials is None:
            return None
        payload = self._cipher.decrypt(row.encrypted_credentials, connection_id=row.id)
        return payload.get("secret")

    async def test(
        self, connection_id: uuid.UUID, prober: ConnectionProber
    ) -> ConnectionTestResult:
        row = await self._load(connection_id)
        secret: str | None = None
        try:
            secret = self._decrypt(row)
        except CredentialDecryptError:
            ok, message, latency = (
                False,
                "憑證無法解密（INTEGRATIONS_ENCRYPTION_KEY 與加密時不符），請重新輸入憑證",
                None,
            )
        else:
            result = await prober.probe(row.type, row.config, secret, name=row.name)
            ok, message, latency = result.ok, result.message, result.latency_ms
        message = scrub_probe_message(message, secret)[:_MESSAGE_MAX]
        tested_at = datetime.now(UTC)
        row.last_tested_at = tested_at
        row.last_test_ok = ok
        row.last_test_message = message
        await self._session.commit()
        await self._audit.record(
            TESTED,
            RESOURCE,
            row.id,
            {"name": row.name, "type": row.type, "ok": ok, "message": message},
        )
        return ConnectionTestResult(ok=ok, message=message, latency_ms=latency, tested_at=tested_at)

    # ---- 內部 resolve ----

    async def resolve(self, connection_id: uuid.UUID, project_id: uuid.UUID) -> ResolvedConnection:
        row = await self._session.get(ExternalConnection, connection_id)
        if row is None:
            raise _not_found()
        base = {
            "project_id": str(project_id),
            "connection_id": str(row.id),
            "name": row.name,
            "type": row.type,
        }
        allowed = await self._session.scalar(
            select(ExternalConnectionProject.project_id).where(
                ExternalConnectionProject.connection_id == row.id,
                ExternalConnectionProject.project_id == project_id,
            )
        )
        if allowed is None:
            await self._audit.record(
                RESOLVE_DENIED,
                RESOURCE,
                row.id,
                {**base, "reason": "project_not_allowed"},
                user_id=None,
            )
            raise AppError(
                403, ErrorCode.INTEGRATION_PROJECT_NOT_ALLOWED, "這個 Project 不在連線的允許清單內"
            )
        if row.status != "active":
            await self._audit.record(
                RESOLVE_DENIED, RESOURCE, row.id, {**base, "reason": "disabled"}, user_id=None
            )
            raise AppError(409, ErrorCode.INTEGRATION_DISABLED, "這條連線已停用")
        try:
            secret = self._decrypt(row)
        except CredentialDecryptError:
            raise AppError(
                503,
                ErrorCode.INTEGRATIONS_KEY_MISMATCH,
                "憑證無法解密：加密金鑰與儲存時不符，請 IT Admin 確認 INTEGRATIONS_ENCRYPTION_KEY",
            ) from None
        await self._audit.record(RESOLVED, RESOURCE, row.id, base, user_id=None)
        return ResolvedConnection(
            connection_id=row.id,
            name=row.name,
            type=row.type,
            config=row.config,
            credentials={} if secret is None else {"secret": secret},
        )
