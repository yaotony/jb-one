"""附件檔案：類型判斷、存檔、抽文字、縮圖。和資料庫無關，方便單元測試。

- 類型白名單：PDF、Word（docx）、Excel（xlsx）、PNG、JPEG、WebP、純文字（txt／md／csv）。
  以副檔名決定類型，瀏覽器宣告的 MIME 必須是該類型認得的寫法（或空白／octet-stream），
  再用檔頭（magic bytes）確認內容真的是那種檔案，三者不一致就拒絕。
- 存放：`<root>/<aa>/<bb>/<uuid>`（aa、bb 取 uuid hex 前四碼），不用原檔名，避免路徑注入與撞名。
- 抽文字：PDF（pypdf）、Word（python-docx）、Excel（openpyxl，每個工作表前 N 列）、純文字直接解碼。
  圖片只產縮圖，辨識留給 AI Gateway（#27）。檔案壞掉、加密或解不開時丟 `UnreadableFileError`。
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from PIL import Image, UnidentifiedImageError

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PNG = "image/png"
JPEG = "image/jpeg"
WEBP = "image/webp"
TXT = "text/plain"
MD = "text/markdown"
CSV = "text/csv"

IMAGE_TYPES = frozenset({PNG, JPEG, WEBP})
TEXT_TYPES = frozenset({TXT, MD, CSV})

# 副檔名 → 正式 MIME
_EXTENSIONS: dict[str, str] = {
    ".pdf": PDF,
    ".docx": DOCX,
    ".xlsx": XLSX,
    ".png": PNG,
    ".jpg": JPEG,
    ".jpeg": JPEG,
    ".webp": WEBP,
    ".txt": TXT,
    ".md": MD,
    ".markdown": MD,
    ".csv": CSV,
}

# 瀏覽器可能宣告的寫法（Windows 常把 csv 報成 ms-excel、md 報成 text/x-markdown）
_DECLARED_ALIASES: dict[str, frozenset[str]] = {
    PDF: frozenset({PDF, "application/x-pdf"}),
    DOCX: frozenset({DOCX}),
    XLSX: frozenset({XLSX}),
    PNG: frozenset({PNG}),
    JPEG: frozenset({JPEG, "image/jpg", "image/pjpeg"}),
    WEBP: frozenset({WEBP}),
    TXT: frozenset({TXT}),
    MD: frozenset({MD, "text/x-markdown", TXT}),
    CSV: frozenset({CSV, "application/csv", "application/vnd.ms-excel", TXT}),
}
_GENERIC_DECLARED = frozenset({"", "application/octet-stream"})

ALLOWED_MIME_TYPES = frozenset(_EXTENSIONS.values())
ALLOWED_EXTENSIONS = frozenset(_EXTENSIONS)

XLSX_MAX_ROWS = 200  # 每個工作表最多讀幾列
XLSX_MAX_SHEETS = 20
EXTRACTED_TEXT_MAX_CHARS = 200_000
THUMBNAIL_SIZE = (320, 320)
IMAGE_MAX_PIXELS = 50_000_000  # 防解壓縮炸彈


class AttachmentTypeError(ValueError):
    """不在白名單、或宣告的類型與內容不符。訊息直接回給使用者。"""


class UnreadableFileError(ValueError):
    """類型正確但讀不出內容（壞檔、加密、編碼無法辨識）。訊息直接回給使用者。"""


def resolve_mime(filename: str, declared: str | None) -> str:
    """依副檔名與宣告的 MIME 決定正式類型；不在白名單或兩者矛盾時丟 AttachmentTypeError。"""
    suffix = PurePosixPath(filename).suffix.lower()
    mime = _EXTENSIONS.get(suffix)
    if mime is None:
        raise AttachmentTypeError(
            "不支援這種檔案類型；可上傳 PDF、Word（.docx）、Excel（.xlsx）、"
            "PNG／JPEG／WebP 圖片，或 .txt／.md／.csv 純文字"
        )
    normalized = (declared or "").split(";")[0].strip().lower()
    if normalized not in _GENERIC_DECLARED and normalized not in _DECLARED_ALIASES[mime]:
        raise AttachmentTypeError(f"檔案類型（{normalized}）和副檔名（{suffix}）不一致")
    return mime


def check_signature(mime: str, head: bytes) -> None:
    """用檔頭確認內容：副檔名改成 .pdf 的執行檔之類會在這裡擋下。"""
    ok: bool
    if mime == PDF:
        ok = head.startswith(b"%PDF-")
    elif mime in (DOCX, XLSX):
        ok = head.startswith(b"PK\x03\x04")
    elif mime == PNG:
        ok = head.startswith(b"\x89PNG\r\n\x1a\n")
    elif mime == JPEG:
        ok = head.startswith(b"\xff\xd8\xff")
    elif mime == WEBP:
        ok = head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    else:  # 純文字：不能含 NUL（二進位檔的特徵）
        ok = b"\x00" not in head
    if not ok:
        raise AttachmentTypeError("檔案內容和副檔名不符，請確認檔案沒有損壞或被改過副檔名")


def safe_filename(filename: str) -> str:
    """只留檔名本身（去掉路徑），移除控制字元，長度限制 255。"""
    name = PurePosixPath(filename.replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    if len(name) > 255:
        suffix = PurePosixPath(name).suffix[:20]
        name = name[: 255 - len(suffix)] + suffix
    return name or "attachment"


@dataclass(frozen=True)
class StoredPaths:
    relative: str  # 相對於 ATTACHMENT_ROOT，存進 attachments.storage_path
    absolute: Path

    @property
    def thumbnail_relative(self) -> str:
        return f"{self.relative}.thumb.jpg"


def storage_paths(root: Path, file_id: uuid.UUID) -> StoredPaths:
    hex_id = file_id.hex
    relative = f"{hex_id[:2]}/{hex_id[2:4]}/{hex_id}"
    return StoredPaths(relative=relative, absolute=root / relative)


def resolve_stored(root: Path, relative: str) -> Path:
    """把資料庫裡的相對路徑轉回絕對路徑，並確認沒有跳出 root。"""
    base = root.resolve()
    path = (base / relative).resolve()
    if base not in path.parents:
        raise ValueError("附件路徑不在 ATTACHMENT_ROOT 底下")
    return path


# ---- 抽文字 ----


def _limit(text: str) -> str | None:
    text = text.replace("\x00", "").strip()
    if not text:
        return None
    return text[:EXTRACTED_TEXT_MAX_CHARS]


def _pdf_text(data: bytes) -> str | None:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UnreadableFileError("這份 PDF 有密碼保護，請移除密碼後再上傳")
        parts: list[str] = []
        total = 0
        for page in reader.pages:
            chunk = page.extract_text() or ""
            parts.append(chunk)
            total += len(chunk)
            if total >= EXTRACTED_TEXT_MAX_CHARS:
                break
    except UnreadableFileError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise UnreadableFileError("無法讀取這份 PDF，檔案可能已損壞") from exc
    return _limit("\n".join(parts))


def _docx_text(data: bytes) -> str | None:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise UnreadableFileError("無法讀取這份 Word 檔，檔案可能已損壞") from exc
    lines: list[str] = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lines.append("\t".join(cell.text for cell in row.cells))
    return _limit("\n".join(lines))


def _cell(value: object) -> str:
    return "" if value is None else str(value)


def _xlsx_text(data: bytes) -> str | None:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise UnreadableFileError("無法讀取這份 Excel 檔，檔案可能已損壞") from exc
    try:
        blocks: list[str] = []
        for sheet in workbook.worksheets[:XLSX_MAX_SHEETS]:
            rows: Iterable[tuple[object, ...]] = sheet.iter_rows(
                max_row=XLSX_MAX_ROWS, values_only=True
            )
            lines = ["\t".join(_cell(v) for v in row).rstrip() for row in rows]
            body = "\n".join(line for line in lines if line)
            if body:
                blocks.append(f"## {sheet.title}\n{body}")
    finally:
        workbook.close()
    return _limit("\n\n".join(blocks))


def _plain_text(data: bytes) -> str | None:
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return _limit(data.decode(encoding))
        except UnicodeDecodeError:
            continue
    raise UnreadableFileError("無法辨識文字編碼，請另存成 UTF-8 後再上傳")


def extract_text(mime: str, data: bytes) -> str | None:
    """抽出文字；圖片回 None（辨識留給 #27）。"""
    if mime == PDF:
        return _pdf_text(data)
    if mime == DOCX:
        return _docx_text(data)
    if mime == XLSX:
        return _xlsx_text(data)
    if mime in TEXT_TYPES:
        return _plain_text(data)
    return None


def make_thumbnail(data: bytes) -> bytes:
    """產生 JPEG 縮圖（最長邊 320px）；同時驗證圖片可以解碼。"""
    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
            if width * height > IMAGE_MAX_PIXELS:
                raise UnreadableFileError("圖片解析度過大，請縮小後再上傳")
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.thumbnail(THUMBNAIL_SIZE)
            rgb = image.convert("RGB")
            out = io.BytesIO()
            rgb.save(out, format="JPEG", quality=82)
            return out.getvalue()
    except UnreadableFileError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise UnreadableFileError("無法讀取這張圖片，檔案可能已損壞") from exc
    except Image.DecompressionBombError as exc:  # pragma: no cover - 上面的像素檢查通常先擋下
        raise UnreadableFileError("圖片解析度過大，請縮小後再上傳") from exc
