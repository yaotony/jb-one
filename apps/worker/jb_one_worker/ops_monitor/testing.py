"""測試用的假規則檔寫入器：全部在記憶體（`files[path]`），`writes` 記錄寫入順序。"""

from __future__ import annotations


class FakeRulesWriter:
    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.writes: list[str] = []

    async def read(self, path: str) -> str | None:
        return self.files.get(path)

    async def write(self, path: str, content: str) -> None:
        self.files[path] = content
        self.writes.append(path)
