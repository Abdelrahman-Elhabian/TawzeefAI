"""Document extraction entrypoint spawning extract_worker in a sandboxed subprocess (no secrets, no network)."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.config import get_settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Extracted:
    text: str
    flags: list[str] = field(default_factory=list)


def extract_text(filename: str, content: bytes, *, isolated: bool = True) -> Extracted:
    """Extract readable text and security flags from a validated PDF or DOCX."""
    cfg = get_settings()
    if not isolated:
        from app.ingest import extract_worker

        raw = (
            extract_worker._extract_docx(
                content,
                cfg.docx_max_uncompressed_mb * 1024 * 1024,
                cfg.docx_max_entries,
            )
            if filename.lower().endswith(".docx")
            else extract_worker._extract_pdf(content)
        )
        return Extracted(text=raw["text"], flags=raw["flags"])

    # Minimal environment: strip ALL API keys, DB credentials, and vault secrets!
    minimal_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PYTHONPATH": str(PROJECT_ROOT),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    payload = json.dumps({
        "filename": filename,
        "content_b64": base64.b64encode(content).decode("ascii"),
        "max_memory_mb": cfg.extract_max_memory_mb,
        "max_uncompressed_bytes": cfg.docx_max_uncompressed_mb * 1024 * 1024,
        "max_entries": cfg.docx_max_entries,
    })
    proc = subprocess.run(
        [sys.executable, "-m", "app.ingest.extract_worker"],
        input=payload,
        capture_output=True,
        text=True,
        timeout=cfg.extract_timeout_seconds,
        env=minimal_env,
        cwd=str(PROJECT_ROOT),
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "extraction failed").strip()[:200]
        raise ValueError(f"isolated extraction failed: {err}")
    data = json.loads(proc.stdout)
    return Extracted(text=data["text"], flags=list(data.get("flags") or []))
