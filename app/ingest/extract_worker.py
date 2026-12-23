"""Isolated subprocess extractor for untrusted PDF/DOCX files.

Launched with stripped environment (zero secrets), socket creation blocked, timeout, and memory limit.
Reads JSON {filename, content_b64, max_uncompressed_bytes, max_entries} on stdin; writes JSON result on stdout.
"""

from __future__ import annotations

import base64
import io
import json
import re
import socket
import sys
import zipfile

TINY_PT = 3.0
HIDDEN_MIN_CHARS = 10


def _disable_network() -> None:
    def _blocked(*_args, **_kwargs):
        raise RuntimeError("network access is prohibited inside document extractor")

    socket.socket = _blocked  # type: ignore[assignment]
    socket.create_connection = _blocked  # type: ignore[assignment]


def _apply_memory_limit(max_mb: int) -> None:
    try:
        import resource

        limit = max_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except Exception:
        pass


def _is_white(color) -> bool:
    if color is None:
        return False
    if isinstance(color, (int, float)):
        color = (color,)
    vals = list(color)
    if len(vals) in (1, 3):
        return all(v >= 0.99 for v in vals)
    if len(vals) == 4:
        return all(v <= 0.01 for v in vals)
    return False


def _remove_hidden(text: str, hidden: str) -> str:
    tokens = hidden.split()
    if not tokens:
        return text
    pattern = r"\s*".join(re.escape(t) for t in tokens[:400])
    return re.sub(pattern, " ", text)


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _extract_pdf(content: bytes) -> dict:
    import pdfplumber
    from pypdf import PdfReader

    from app.ingest.injection import detect_injection, detect_invisible_chars

    reader = PdfReader(io.BytesIO(content))
    if reader.is_encrypted:
        reader.decrypt("")
    text = "\n".join((p.extract_text() or "") for p in reader.pages[:30])
    flags: list[str] = []
    hidden_chars: list[str] = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages[:15]:
            for ch in page.chars:
                if ch.get("size", 10) < TINY_PT or _is_white(ch.get("non_stroking_color")):
                    hidden_chars.append(ch["text"])
    hidden = "".join(hidden_chars)
    if len(hidden.strip()) >= HIDDEN_MIN_CHARS:
        flags.append("hidden_text")
        text = _remove_hidden(text, hidden)
    if detect_injection(text + "\n" + hidden):
        flags.append("possible_injection")
    if detect_invisible_chars(text + hidden):
        flags.append("invisible_characters")
    return {"text": _tidy(text), "flags": sorted(set(flags))}


def _run_is_hidden(run) -> bool:
    font = run.font
    if font.hidden:
        return True
    if font.size is not None and font.size.pt < TINY_PT:
        return True
    rgb = font.color.rgb if font.color is not None and font.color.type is not None else None
    return rgb is not None and str(rgb).upper() == "FFFFFF"


def _extract_docx(content: bytes, max_uncompressed_bytes: int, max_entries: int) -> dict:
    from docx import Document

    from app.ingest.injection import detect_injection, detect_invisible_chars

    flags: list[str] = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise ValueError("docx_too_many_entries")
        if sum(i.file_size for i in infos) > max_uncompressed_bytes:
            raise ValueError("docx_zip_bomb")
        for info in infos:
            if info.filename.startswith("word/embeddings/"):
                flags.append("embedded_file")
            if info.filename.endswith(".rels"):
                rel_xml = zf.read(info.filename).decode("utf-8", errors="ignore")
                if 'TargetMode="External"' in rel_xml or "TargetMode='External'" in rel_xml:
                    flags.append("external_link")

    doc = Document(io.BytesIO(content))
    paragraphs = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paragraphs.extend(cell.paragraphs)

    lines: list[str] = []
    hidden_count = 0
    hidden_text: list[str] = []
    visible_text: list[str] = []
    for p in paragraphs:
        visible: list[str] = []
        for run in p.runs:
            if _run_is_hidden(run):
                hidden_count += len(run.text.strip())
                hidden_text.append(run.text)
            else:
                visible.append(run.text)
                visible_text.append(run.text)
        line = "".join(visible).strip()
        if line:
            lines.append(line)

    if hidden_count >= HIDDEN_MIN_CHARS:
        flags.append("hidden_text")
    joined_all = " ".join(visible_text) + "\n" + " ".join(hidden_text)
    if detect_injection(joined_all):
        flags.append("possible_injection")
    if detect_invisible_chars(joined_all):
        flags.append("invisible_characters")
    return {"text": _tidy("\n".join(lines)), "flags": sorted(set(flags))}


def main() -> int:
    _disable_network()
    payload = json.loads(sys.stdin.read())
    _apply_memory_limit(int(payload.get("max_memory_mb", 512)))
    filename = payload["filename"]
    content = base64.b64decode(payload["content_b64"])
    if filename.lower().endswith(".docx"):
        result = _extract_docx(
            content,
            int(payload.get("max_uncompressed_bytes", 25 * 1024 * 1024)),
            int(payload.get("max_entries", 500)),
        )
    else:
        result = _extract_pdf(content)
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
