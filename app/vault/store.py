"""Encrypted local file and PII vault using AES-256-GCM outside the web root."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

_SAFE_REF = re.compile(r"^[a-z0-9_\-/]{4,200}\.enc$")


@dataclass(frozen=True)
class VaultObject:
    blob_ref: str
    key_id: str
    sha256: str
    byte_size: int


def _decode_master_key(raw: str | None = None) -> bytes:
    value = raw or get_settings().vault_master_key
    try:
        key = base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ValueError("VAULT_MASTER_KEY must be valid base64 encoding a 32-byte AES-256 key") from exc
    if len(key) != 32:
        raise ValueError(f"VAULT_MASTER_KEY must decode to exactly 32 bytes (got {len(key)})")
    return key


class EncryptedVault:
    """Stores blobs as AES-256-GCM envelopes: magic(4) | version(1) | key_id_len(1) | key_id | nonce(12) | ciphertext."""

    MAGIC = b"TVF1"
    FORMAT_VERSION = 1

    def __init__(self, base_dir: Path | None = None, *, master_key: str | None = None, key_id: str | None = None):
        cfg = get_settings()
        self.base_dir = (base_dir or cfg.resolve_path(cfg.vault_dir)).resolve()
        self.key_id = key_id or cfg.vault_key_id
        self._key = _decode_master_key(master_key)
        self._aead = AESGCM(self._key)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.base_dir, 0o700)
        except OSError:
            pass

    def _safe_path(self, blob_ref: str) -> Path:
        if not _SAFE_REF.match(blob_ref) or ".." in blob_ref:
            raise ValueError(f"invalid vault reference: {blob_ref!r}")
        target = (self.base_dir / blob_ref).resolve()
        if self.base_dir not in target.parents:
            raise ValueError("vault path traversal blocked")
        return target

    def encrypt_bytes(self, plaintext: bytes, *, aad: bytes = b"") -> bytes:
        nonce = os.urandom(12)
        key_id_bytes = self.key_id.encode("ascii")[:64]
        header = self.MAGIC + bytes([self.FORMAT_VERSION, len(key_id_bytes)]) + key_id_bytes + nonce
        ciphertext = self._aead.encrypt(nonce, plaintext, header + aad)
        return header + ciphertext

    def decrypt_bytes(self, envelope: bytes, *, aad: bytes = b"") -> tuple[bytes, str]:
        if len(envelope) < 6 + 12 + 16 or envelope[:4] != self.MAGIC:
            raise ValueError("corrupt or unrecognized vault envelope")
        version = envelope[4]
        if version != self.FORMAT_VERSION:
            raise ValueError(f"unsupported vault envelope version: {version}")
        key_id_len = envelope[5]
        header_end = 6 + key_id_len + 12
        if len(envelope) < header_end + 16:
            raise ValueError("truncated vault envelope")
        key_id = envelope[6 : 6 + key_id_len].decode("ascii")
        nonce = envelope[6 + key_id_len : header_end]
        header = envelope[:header_end]
        ciphertext = envelope[header_end:]
        try:
            plaintext = self._aead.decrypt(nonce, ciphertext, header + aad)
        except InvalidTag as exc:
            raise ValueError("vault integrity verification failed (wrong key or tampered data)") from exc
        return plaintext, key_id

    def put_bytes(self, namespace: str, plaintext: bytes, *, aad: bytes = b"") -> VaultObject:
        ns = re.sub(r"[^a-z0-9_]", "", namespace.lower()) or "blob"
        blob_ref = f"{ns}/{uuid.uuid4().hex}.enc"
        path = self._safe_path(blob_ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        envelope = self.encrypt_bytes(plaintext, aad=aad)
        tmp = path.with_suffix(".enc.tmp")
        tmp.write_bytes(envelope)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return VaultObject(
            blob_ref=blob_ref,
            key_id=self.key_id,
            sha256=hashlib.sha256(plaintext).hexdigest(),
            byte_size=len(plaintext),
        )

    def get_bytes(self, blob_ref: str, *, aad: bytes = b"") -> bytes:
        path = self._safe_path(blob_ref)
        if not path.is_file():
            raise FileNotFoundError(f"vault object not found: {blob_ref}")
        plaintext, _ = self.decrypt_bytes(path.read_bytes(), aad=aad)
        return plaintext

    def put_json(self, namespace: str, data: dict, *, aad: bytes = b"") -> VaultObject:
        return self.put_bytes(namespace, json.dumps(data, ensure_ascii=False).encode("utf-8"), aad=aad)

    def get_json(self, blob_ref: str, *, aad: bytes = b"") -> dict:
        return json.loads(self.get_bytes(blob_ref, aad=aad).decode("utf-8"))

    def delete(self, blob_ref: str) -> bool:
        try:
            path = self._safe_path(blob_ref)
        except ValueError:
            return False
        if path.is_file():
            path.unlink()
            return True
        return False

    def encrypt_string_inline(self, value: str, *, aad: bytes = b"") -> str:
        return base64.b64encode(self.encrypt_bytes(value.encode("utf-8"), aad=aad)).decode("ascii")

    def decrypt_string_inline(self, encoded: str, *, aad: bytes = b"") -> str:
        plaintext, _ = self.decrypt_bytes(base64.b64decode(encoded), aad=aad)
        return plaintext.decode("utf-8")

    def cleanup_orphans(self, active_refs: set[str]) -> int:
        """Delete encrypted blobs in vault_dir not referenced by any active DB record."""
        removed = 0
        for file_path in self.base_dir.rglob("*.enc"):
            rel = file_path.relative_to(self.base_dir).as_posix()
            if rel not in active_refs:
                file_path.unlink(missing_ok=True)
                removed += 1
        return removed


def get_vault() -> EncryptedVault:
    return EncryptedVault()
