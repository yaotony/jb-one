"""套件內附的範例 DSL（同時是文件範例、runtime 測試 fixture 與 owner 驗收的比對基準）。"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

MVP_EXAMPLE = "it_request"
"""MVP「IT 工作需求管理系統」（ADR-0012）的範例名稱。"""


def example_names() -> list[str]:
    """列出所有範例名稱（`examples/*.json` 的檔名）。"""
    folder = resources.files("jb_one_dsl").joinpath("examples")
    return sorted(
        item.name.removesuffix(".json") for item in folder.iterdir() if item.name.endswith(".json")
    )


def load_example(name: str) -> dict[str, Any]:
    """讀取範例 DSL，每次回傳新的 dict（呼叫端可以自由修改）。"""
    if name not in example_names():
        raise KeyError(f"沒有名為 {name!r} 的範例 DSL（可用：{'、'.join(example_names())}）")
    text = resources.files("jb_one_dsl").joinpath("examples", f"{name}.json").read_text("utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def mvp_example() -> dict[str, Any]:
    """MVP「IT 工作需求管理系統」範例 DSL。"""
    return load_example(MVP_EXAMPLE)
