"""Fernet encryption for AI API keys.

The key file lives next to the database (`secret.key`, mode 0600) and is never written to SQLite, so database backups
do not expose stored API keys. Uses the same file path as `core/secret.py` (deriving a 32-byte Fernet key via SHA-256)
so both subsystems share one key file seamlessly.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("mcmanagerbot.ai.crypto")


def key_file_path(cfg: Any) -> Path:
    data_dir = getattr(cfg, "data_dir", None)
    if data_dir is not None:
        return Path(data_dir) / "secret.key"
    return Path(cfg.db_path).parent / "secret.key"


def _derive_fernet_key(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())


def _read_key_bytes(cfg: Any, *, create: bool) -> bytes | None:
    configured = getattr(cfg, "secret_key", None)
    if configured and configured.strip():
        return _derive_fernet_key(configured.strip().encode("utf-8"))
    path = key_file_path(cfg)
    try:
        raw = path.read_bytes().strip()
        if len(raw) >= 32:
            return _derive_fernet_key(raw)
    except FileNotFoundError:
        if not create:
            return None
    if not create:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    generated = Fernet.generate_key()
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raw = path.read_bytes().strip()
        if len(raw) >= 32:
            return _derive_fernet_key(raw)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, generated)
    finally:
        os.close(fd)
    log.info("created AI secret key file (%s)", path)
    return _derive_fernet_key(generated)


def encrypt(cfg: Any, text: str) -> str:
    """Encrypt a plaintext API key; creates the key file on first use."""
    if not text:
        return ""
    fkey = _read_key_bytes(cfg, create=True)
    assert fkey is not None
    return Fernet(fkey).encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(cfg: Any, token: str) -> str | None:
    """Decrypt a stored API key. Returns None on InvalidToken or missing key file (never creates a new key)."""
    if not token:
        return ""
    fkey = _read_key_bytes(cfg, create=False)
    if fkey is None:
        return None
    try:
        return Fernet(fkey).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        return None


def key_hint(key: str) -> str:
    """Masked display hint: first 6 chars + '…' + last 4 (or '—' when empty)."""
    k = (key or "").strip()
    if not k:
        return "—"
    if len(k) <= 10:
        return k[:2] + "…" + k[-2:] if len(k) >= 4 else "…"
    return f"{k[:6]}…{k[-4:]}"
