#!/usr/bin/env python3
"""Markdown 相對連結檢查（P3-g #85）：`[文字](相對路徑#錨點)` 指到的檔案與標題要存在。

- 只檢查 repo 內的相對連結（略過 http、https、mailto 與純 `#錨點` 以外的絕對路徑）。
- 錨點照 GitHub 的規則由標題產生（小寫、去掉標點、空白換成 `-`、重複標題加 `-1`）；中文字保留。
- fenced code block 內的內容不檢查。

用法：python3 scripts/check-doc-links.py [檔案或目錄 ...]（預設：根目錄的 *.md 與 docs/**/*.md）
結束碼：有壞連結為 1，否則 0。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
LINK = re.compile(r"(?<!\!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def slug(title: str) -> str:
    title = re.sub(r"`([^`]*)`", r"\1", title)
    title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
    title = re.sub(r"[*_~]", "", title)
    title = title.strip().lower()
    title = re.sub(r"[^\w\- ]", "", title, flags=re.UNICODE)
    return title.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING.match(line)
        if m:
            base = slug(m.group(2))
            n = counts.get(base, 0)
            counts[base] = n + 1
            found.add(base if n == 0 else f"{base}-{n}")
    return found


def collect(args: list[str]) -> list[Path]:
    if not args:
        return sorted(ROOT.glob("*.md")) + sorted((ROOT / "docs").rglob("*.md"))
    files: list[Path] = []
    for arg in args:
        p = Path(arg).resolve()
        files += sorted(p.rglob("*.md")) if p.is_dir() else [p]
    return files


def main() -> int:
    cache: dict[Path, set[str]] = {}
    bad: list[str] = []
    checked = 0
    for md in collect(sys.argv[1:]):
        in_fence = False
        for lineno, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            line = re.sub(r"`[^`]*`", "", line)  # inline code 裡的 [x](y) 不是連結
            for m in LINK.finditer(line):
                target = m.group(1)
                if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("//"):
                    continue
                file_part, _, frag = target.partition("#")
                dest = md if not file_part else (md.parent / unquote(file_part)).resolve()
                checked += 1
                rel = md.relative_to(ROOT)
                if not dest.exists():
                    bad.append(f"{rel}:{lineno}  {target}  （檔案不存在）")
                    continue
                if frag and dest.suffix == ".md":
                    if dest not in cache:
                        cache[dest] = anchors(dest)
                    if unquote(frag).lower() not in cache[dest]:
                        bad.append(f"{rel}:{lineno}  {target}  （找不到錨點）")
    print(f"檢查 {checked} 個相對連結，壞連結 {len(bad)} 個")
    for item in bad:
        print(f"  {item}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
