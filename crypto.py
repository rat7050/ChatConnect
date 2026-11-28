"""crypto.py — AES-256-GCM encryption for ChatConnect messages.

Architecture
------------
* Production loads a stable key from CHATCONNECT_ENCRYPTION_KEY; local runs
  create a key in KEYFILE. Anyone with the database and key can read messages.
* Per-conversation sub-keys are derived with HKDF so that leaking one
  conversation key does not expose others.
* Every encrypted payload is: nonce (12 B) || ciphertext+tag, stored as
  raw bytes in the database.
* Sticker IDs are plain ASCII — they are NOT encrypted (they carry no
  user content).  File names and MIME types are also left unencrypted
  so the server can serve the right Content-Type; only the body text
  and the binary file data are encrypted.
* Backward-compat: if decryption fails we return the original bytes/str
  so old plaintext rows still display correctly after a migration.
"""

import os
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEYFILE = os.environ.get("CHATCONNECT_KEYFILE",
                         os.path.splitext(
                             os.environ.get("CHATCONNECT_DB", "chatconnect.db")
                         )[0] + ".key")

_NONCE_LEN = 12   # bytes — GCM standard
_KEY_LEN   = 32   # bytes — AES-256


# ─────────────────────────────────────────── master key
def _load_or_create_key() -> bytes:
    """Return the configured master key, creating a local key file if needed."""
    configured_key = os.environ.get("CHATCONNECT_ENCRYPTION_KEY")
    if configured_key is not None:
        if len(configured_key) != _KEY_LEN * 2:
            raise RuntimeError("CHATCONNECT_ENCRYPTION_KEY must be 64 hexadecimal characters.")
        try:
            key = bytes.fromhex(configured_key)
        except ValueError as exc:
            raise RuntimeError("CHATCONNECT_ENCRYPTION_KEY must be 64 hexadecimal characters.") from exc
        if len(key) != _KEY_LEN:
            raise RuntimeError("CHATCONNECT_ENCRYPTION_KEY must be 64 hexadecimal characters.")
        return key
    if os.environ.get("VERCEL"):
        raise RuntimeError("Set CHATCONNECT_ENCRYPTION_KEY to a persistent 64-character hexadecimal key on Vercel.")
    if os.path.exists(KEYFILE):
        data = open(KEYFILE, "rb").read()
        if len(data) == _KEY_LEN:
            return data
    key = os.urandom(_KEY_LEN)
    # Write atomically: temp file then rename
    tmp = KEYFILE + ".tmp"
    with open(tmp, "wb") as f:
        f.write(key)
    os.replace(tmp, KEYFILE)
    return key


# Cache after first load — the key never changes at runtime.
_MASTER_KEY: bytes | None = None


def master_key() -> bytes:
    global _MASTER_KEY
    if _MASTER_KEY is None:
        _MASTER_KEY = _load_or_create_key()
    return _MASTER_KEY


# ─────────────────────────────────────────── per-conversation key
def _conv_key(user_a: str, user_b: str) -> bytes:
    """Derive a 32-byte AES key for the conversation between user_a and user_b.

    The two IDs are sorted so the key is the same regardless of direction.
    """
    # Stable ordering so key(A,B) == key(B,A)
    pair = sorted([user_a, user_b])
    info = (pair[0] + ":" + pair[1]).encode()
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=_KEY_LEN,
        salt=None,
        info=info,
    )
    return hkdf.derive(master_key())


# ─────────────────────────────────────────── encrypt / decrypt
def encrypt_bytes(plaintext: bytes, user_a: str, user_b: str) -> bytes:
    """Return nonce||ciphertext (bytes)."""
    key   = _conv_key(user_a, user_b)
    nonce = os.urandom(_NONCE_LEN)
    ct    = AESGCM(key).encrypt(nonce, plaintext, None)
    return nonce + ct


def decrypt_bytes(blob: bytes, user_a: str, user_b: str) -> bytes:
    """Return plaintext, or the original blob if decryption fails (backward-compat)."""
    if len(blob) <= _NONCE_LEN:
        return blob          # too short — plaintext legacy row
    key   = _conv_key(user_a, user_b)
    nonce = blob[:_NONCE_LEN]
    ct    = blob[_NONCE_LEN:]
    try:
        return AESGCM(key).decrypt(nonce, ct, None)
    except Exception:
        return blob          # decryption failed → return as-is (legacy plaintext)


def encrypt_text(text: str, user_a: str, user_b: str) -> bytes:
    """Encrypt a UTF-8 string; returns raw bytes suitable for a BLOB column."""
    return encrypt_bytes(text.encode("utf-8"), user_a, user_b)


def decrypt_text(blob, user_a: str, user_b: str) -> str:
    """Decrypt bytes/memoryview back to a string.

    Falls back gracefully if the value is already a plain string (legacy row)
    or if decryption fails.
    """
    if isinstance(blob, str):
        return blob          # legacy plaintext stored as TEXT
    if blob is None:
        return ""
    raw = bytes(blob)        # memoryview → bytes
    result = decrypt_bytes(raw, user_a, user_b)
    try:
        return result.decode("utf-8")
    except UnicodeDecodeError:
        # Could not decode — return hex so we never crash the UI
        return result.decode("latin-1")
