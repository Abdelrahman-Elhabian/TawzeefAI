"""Streaming CV upload validator enforcing the 7 standardized codes + DOCX zip-bomb checks."""

from __future__ import annotations

import io
import zipfile
from typing import BinaryIO

from pypdf import PdfReader

from app.config import get_settings
from app.schemas.contracts import FileValidationError

MIN_TEXT_CHARS = 50


def read_limited_stream(stream: BinaryIO, max_bytes: int) -> bytes:
    """Read at most max_bytes + 1 without buffering an arbitrarily large upload into RAM."""
    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = stream.read(min(65536, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _validate_pdf(content: bytes) -> str:
    if not content.startswith(b"%PDF"):
        raise FileValidationError("wrong_file_type", "The file is named .pdf but its content is not a PDF.")
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and reader.decrypt("") == 0:
            raise FileValidationError("password_protected", "The PDF is password protected. Upload an unlocked copy.")
        text = "".join((page.extract_text() or "") for page in reader.pages)
    except FileValidationError:
        raise
    except Exception as exc:
        raise FileValidationError("corrupt_pdf", "The PDF is damaged and cannot be read.") from exc
    if len(text.strip()) < MIN_TEXT_CHARS:
        raise FileValidationError("no_text_layer", "The PDF has no readable text (probably a scan). Upload a text-based PDF.")
    return "application/pdf"


def _validate_docx(content: bytes, *, max_uncompressed_bytes: int, max_entries: int) -> str:
    from docx import Document

    if not content.startswith(b"PK"):
        raise FileValidationError("wrong_file_type", "The file is named .docx but its content is not a Word document.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise FileValidationError("too_large", f"DOCX archive contains too many entries (>{max_entries}).")
            total_uncompressed = sum(info.file_size for info in infos)
            if total_uncompressed > max_uncompressed_bytes:
                raise FileValidationError("too_large", "DOCX uncompressed content exceeds safety limit.")
            if "word/document.xml" not in zf.namelist():
                raise FileValidationError("wrong_file_type", "Archive is missing word/document.xml.")
        doc = Document(io.BytesIO(content))
        text = "\n".join(p.text for p in doc.paragraphs)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    text += "\n" + cell.text
    except FileValidationError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise FileValidationError("wrong_file_type", "The Word document is damaged or not a real .docx file.") from exc
    if len(text.strip()) < MIN_TEXT_CHARS:
        raise FileValidationError("no_text_layer", "The document has no readable text.")
    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def validate_file(filename: str, content: bytes, *, max_bytes: int | None = None) -> tuple[str, str]:
    """Validate uploaded CV bytes. Returns (ext, canonical_mime_type)."""
    cfg = get_settings()
    limit = max_bytes if max_bytes is not None else cfg.max_upload_bytes
    if not content:
        raise FileValidationError("empty_file", "The file is empty.")
    if len(content) > limit:
        raise FileValidationError("too_large", f"The file is larger than {cfg.max_upload_mb} MB.")
    ext = _extension(filename)
    if ext not in ("pdf", "docx"):
        raise FileValidationError("unsupported_extension", "Only PDF and DOCX files are accepted.")
    if ext == "pdf":
        mime = _validate_pdf(content)
    else:
        mime = _validate_docx(
            content,
            max_uncompressed_bytes=cfg.docx_max_uncompressed_mb * 1024 * 1024,
            max_entries=cfg.docx_max_entries,
        )
    return ext, mime
