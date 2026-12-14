"""Encrypting a secret (the GitHub token) before it is stored in the database.

The key never lives in the database: it comes from SECRET_KEY in the configuration, or else from a key file next to
the database that only the bot can read (created on first use). A database backup (the daily file sent in Telegram)
therefore does not carry a usable secret on its own.

Construction (Python's standard library only): encrypt-then-MAC. The keystream is HMAC-SHA256(enc_key, nonce ‖ counter)
(a PRF in counter mode), the tag is HMAC-SHA256(mac_key, version ‖ nonce ‖ ciphertext); both keys are derived from
the master key with HMAC and different labels. A wrong key or a changed value is detected (the tag) and never yields
a wrong secret."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path

log = logging.getLogger("mcmanagerbot.secret")

PREFIX = "v1:"
NONCE = 16
TAG = 32


class SecretError(Exception):
    """The value can't be decrypted (another key, or it was changed)."""


def _derive(master: bytes, label: bytes) -> bytes:
    return hmac.new(master, b"mcmanagerbot/" + label, hashlib.sha256).digest()


def _stream(key: bytes, nonce: bytes, size: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:size])


class Box:
    def __init__(self, master: bytes):
        if len(master) < 16:
            raise ValueError("the secret key is too short")
        self._enc = _derive(master, b"enc")
        self._mac = _derive(master, b"mac")

    def seal(self, value: str) -> str:
        data = value.encode("utf-8")
        nonce = secrets.token_bytes(NONCE)
        ct = bytes(a ^ b for a, b in zip(data, _stream(self._enc, nonce, len(data))))
        tag = hmac.new(self._mac, PREFIX.encode() + nonce + ct, hashlib.sha256).digest()
        return PREFIX + base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")

    def open(self, sealed: str) -> str:
        if not sealed.startswith(PREFIX):
            raise SecretError("unknown format")
        try:
            raw = base64.urlsafe_b64decode(sealed[len(PREFIX):].encode("ascii"))
        except (ValueError, UnicodeEncodeError) as e:
            raise SecretError("damaged value") from e
        if len(raw) < NONCE + TAG:
            raise SecretError("damaged value")
        nonce, ct, tag = raw[:NONCE], raw[NONCE:-TAG], raw[-TAG:]
        want = hmac.new(self._mac, PREFIX.encode() + nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, want):
            raise SecretError("wrong key or changed value")
        data = bytes(a ^ b for a, b in zip(ct, _stream(self._enc, nonce, len(ct))))
        return data.decode("utf-8")


def load_key(configured: str | None, key_file: Path) -> bytes:
    """The master key: SECRET_KEY from the configuration, else the key file (made on first use, readable by the bot
    only)."""
    if configured and configured.strip():
        return hashlib.sha256(configured.strip().encode("utf-8")).digest()
    try:
        raw = key_file.read_bytes().strip()
        if len(raw) >= 32:
            return hashlib.sha256(raw).digest()
    except FileNotFoundError:
        pass
    key_file.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32).encode("ascii")
    try:
        fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raw = key_file.read_bytes().strip()
        if len(raw) >= 32:
            return hashlib.sha256(raw).digest()
        fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, value)
    finally:
        os.close(fd)
    log.info("created a new secret key file (%s)", key_file)
    return hashlib.sha256(value).digest()
