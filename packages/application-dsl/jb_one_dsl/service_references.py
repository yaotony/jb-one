"""DSL 的 services 段落與程式碼服務 manifest 的對照（P4-b）。

`validate()` 只看 DSL 自己；DSL 宣告的服務有沒有真的存在於應用 repo，要拿 repo 根目錄的
`jb-one.manifest.json` 來比。這裡只讀 manifest 的 `services[].name`／`kind`（鴨子型別），
不 import manifest 的 Schema 套件，兩邊互不相依。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from jb_one_dsl.issues import PathPart, ValidationIssue, ValidationResult, json_path
from jb_one_dsl.v1_0 import models as m
from jb_one_dsl.validation import validate


def check_service_references(dsl: object, manifest: Mapping[str, Any]) -> ValidationResult:
    """DSL 通過驗證，且 services 段落、嵌入頁、actions、選單引用的服務都存在於 manifest。"""
    result = validate(dsl)
    if not result.ok or result.dsl is None:
        return result
    kinds = _manifest_kinds(manifest)
    if kinds is None:
        return ValidationResult(
            issues=(
                ValidationIssue(
                    "$",
                    "manifest.invalid",
                    "manifest 必須有 services 陣列，且每個項目都有字串型別的 name 與 kind",
                ),
            ),
            dsl_version=result.dsl_version,
        )
    issues = _Checker(result.dsl, kinds).run()
    if issues:
        return ValidationResult(issues=tuple(issues), dsl_version=result.dsl_version)
    return result


def _manifest_kinds(manifest: object) -> dict[str, str] | None:
    if not isinstance(manifest, Mapping):
        return None
    services = manifest.get("services")
    if not isinstance(services, list):
        return None
    kinds: dict[str, str] = {}
    for item in services:
        if not isinstance(item, Mapping):
            return None
        name, kind = item.get("name"), item.get("kind")
        if not isinstance(name, str) or not isinstance(kind, str):
            return None
        kinds.setdefault(name, kind)
    return kinds


class _Checker:
    def __init__(self, dsl: m.ApplicationDsl, kinds: dict[str, str]) -> None:
        self.dsl = dsl
        self.kinds = kinds
        self.issues: list[ValidationIssue] = []

    def add(self, path: Sequence[PathPart], code: str, message: str) -> None:
        self.issues.append(ValidationIssue(json_path(path), code, message))

    def run(self) -> list[ValidationIssue]:
        for i, service in enumerate(self.dsl.services):
            self.check_declared(service, ("services", i))
        for i, page in enumerate(self.dsl.pages):
            path = ("pages", i)
            if isinstance(page, m.EmbeddedServicePage):
                self.need_kind(page.service, "page", (*path, "service"), "嵌入頁")
            elif isinstance(page, m.ListPage | m.DetailPage):
                for j, action in enumerate(page.actions):
                    self.need_kind(action.service, "api", (*path, "actions", j, "service"), "動作")
        for i, item in enumerate(self.dsl.menu):
            self.check_menu(item, ("menu", i))
        return self.issues

    def check_declared(self, service: m.Service, path: tuple[PathPart, ...]) -> None:
        actual = self.kinds.get(service.code)
        if actual is None:
            have = "、".join(sorted(self.kinds)) or "（空）"
            self.add(
                (*path, "code"),
                "ref.service_not_in_manifest",
                f"DSL 宣告的程式碼服務 {service.code!r} 不在 manifest 裡；manifest 有：{have}",
            )
            return
        if service.kind is not None and service.kind != actual:
            self.add(
                (*path, "kind"),
                "ref.service_kind_mismatch",
                f"程式碼服務 {service.code!r} 在 DSL 寫 {service.kind}，manifest 是 {actual}",
            )
        elif service.kind is None:
            if service.endpoints and actual == "page":
                self.add(
                    (*path, "endpoints"),
                    "ref.service_kind_mismatch",
                    f"程式碼服務 {service.code!r} 宣告了 endpoints，但 manifest 的種類是 page",
                )
            if service.pages and actual == "api":
                self.add(
                    (*path, "pages"),
                    "ref.service_kind_mismatch",
                    f"程式碼服務 {service.code!r} 宣告了 pages，但 manifest 的種類是 api",
                )

    def need_kind(self, code: str, expected: str, path: Sequence[PathPart], what: str) -> None:
        actual = self.kinds.get(code)
        if actual is not None and actual != expected:
            self.add(
                path,
                "ref.service_kind_mismatch",
                f"{what}引用的程式碼服務 {code!r} 在 manifest 是 {actual}，需要 {expected}",
            )

    def check_menu(self, item: m.MenuItem, path: tuple[PathPart, ...]) -> None:
        if isinstance(item, m.MenuGroup):
            for i, child in enumerate(item.children):
                self.check_menu(child, (*path, "children", i))
        elif isinstance(item, m.MenuServicePageItem):
            self.need_kind(
                item.service_page.service, "page", (*path, "service_page", "service"), "選單"
            )
