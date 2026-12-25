"""附件檔案服務（不需要資料庫）：類型白名單、檔頭檢查、抽文字、縮圖、存放路徑。"""

from __future__ import annotations

import io
import uuid
from pathlib import Path

import pytest
from PIL import Image

from app.services import attachment_files as files
from tests.attachment_samples import docx_bytes, pdf_bytes, png_bytes, xlsx_bytes


@pytest.mark.parametrize(
    ("filename", "declared", "expected"),
    [
        ("需求.pdf", "application/pdf", files.PDF),
        ("規格.DOCX", files.DOCX, files.DOCX),
        ("名單.xlsx", "", files.XLSX),
        ("圖.jpg", "image/jpeg", files.JPEG),
        ("圖.webp", "application/octet-stream", files.WEBP),
        ("readme.md", "text/plain", files.MD),
        ("data.csv", "application/vnd.ms-excel", files.CSV),
        ("note.txt", "text/plain; charset=utf-8", files.TXT),
    ],
)
def test_resolve_mime_accepts_whitelist(filename: str, declared: str, expected: str) -> None:
    assert files.resolve_mime(filename, declared) == expected


@pytest.mark.parametrize(
    ("filename", "declared"),
    [
        ("tool.exe", "application/octet-stream"),
        ("old.doc", "application/msword"),
        ("page.html", "text/html"),
        ("noext", "application/pdf"),
        ("fake.pdf", "image/png"),  # 宣告與副檔名矛盾
    ],
)
def test_resolve_mime_rejects_others(filename: str, declared: str) -> None:
    with pytest.raises(files.AttachmentTypeError):
        files.resolve_mime(filename, declared)


def test_signature_must_match_type() -> None:
    files.check_signature(files.PDF, pdf_bytes()[:16])
    files.check_signature(files.PNG, png_bytes()[:16])
    with pytest.raises(files.AttachmentTypeError):
        files.check_signature(files.PDF, b"MZ\x90\x00 not a pdf")
    with pytest.raises(files.AttachmentTypeError):
        files.check_signature(files.TXT, b"abc\x00def")


def test_extract_pdf_docx_xlsx_and_text() -> None:
    assert "Leave request system" in (files.extract_text(files.PDF, pdf_bytes()) or "")

    docx_text = files.extract_text(files.DOCX, docx_bytes()) or ""
    assert "特休需提前三天申請" in docx_text
    assert "假別\t特休" in docx_text

    xlsx_text = files.extract_text(files.XLSX, xlsx_bytes()) or ""
    assert xlsx_text.startswith("## 員工")
    assert "E004\t員工4\t人資部" in xlsx_text

    assert (
        files.extract_text(files.CSV, "姓名,部門\n小明,資訊\n".encode()) == "姓名,部門\n小明,資訊"
    )
    assert files.extract_text(files.TXT, "繁體中文".encode("cp950")) == "繁體中文"
    assert files.extract_text(files.PNG, png_bytes()) is None


def test_xlsx_reads_only_first_rows() -> None:
    text = files.extract_text(files.XLSX, xlsx_bytes(rows=files.XLSX_MAX_ROWS + 50)) or ""
    assert len(text.splitlines()) == 1 + files.XLSX_MAX_ROWS  # 工作表標題＋前 N 列


def test_corrupt_files_are_unreadable() -> None:
    with pytest.raises(files.UnreadableFileError):
        files.extract_text(files.PDF, b"%PDF-1.4\n garbage")
    with pytest.raises(files.UnreadableFileError):
        files.extract_text(files.DOCX, b"PK\x03\x04 not really a zip")
    with pytest.raises(files.UnreadableFileError):
        files.make_thumbnail(b"\x89PNG\r\n\x1a\n broken")


def test_thumbnail_is_small_jpeg() -> None:
    thumbnail = files.make_thumbnail(png_bytes((1600, 900)))
    with Image.open(io.BytesIO(thumbnail)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 320


def test_storage_paths_use_uuid_not_filename(tmp_path: Path) -> None:
    file_id = uuid.UUID("abcdef01-2345-6789-abcd-ef0123456789")
    paths = files.storage_paths(tmp_path, file_id)
    assert paths.relative == f"ab/cd/{file_id.hex}"
    assert paths.absolute == tmp_path / "ab" / "cd" / file_id.hex
    assert paths.thumbnail_relative.endswith(".thumb.jpg")
    with pytest.raises(ValueError):
        files.resolve_stored(tmp_path, "../../etc/passwd")


def test_safe_filename_strips_path_and_control_chars() -> None:
    assert files.safe_filename("../../etc/passwd") == "passwd"
    assert files.safe_filename("C:\\Users\\me\\需求.pdf") == "需求.pdf"
    assert files.safe_filename("a\x00b\n.txt") == "ab.txt"
    assert files.safe_filename("") == "attachment"
    long_name = "名" * 300 + ".pdf"
    assert len(files.safe_filename(long_name)) == 255
    assert files.safe_filename(long_name).endswith(".pdf")
