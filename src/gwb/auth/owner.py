"""Owner credential storage (D5): auth.json never holds the plaintext.

The owner password protects the approval web page and the OAuth
authorize screen.  ``auth.json`` stores only
``{"ownerToken": "pbkdf2$<iterations>$<salt b64>$<hash b64>"}`` — a
PBKDF2-HMAC-SHA256 hash.  The plaintext exists exactly once, in the
terminal where ``gwb init`` or ``gwb password`` printed it; every later
check recomputes the hash and compares digests with
``hmac.compare_digest``, so a stolen auth.json cannot log anyone in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from pathlib import Path

from gwb.config import secure_dir
from gwb.files.write import atomic_write

#: PBKDF2 iteration count (D5).
ITERATIONS = 200_000
#: Fresh random salt bytes per hash.
_SALT_BYTES = 16
#: The storage scheme tag; also the prefix of every stored value.
_SCHEME = "pbkdf2"


def generate_token() -> str:
    """A new owner password: ``secrets.token_urlsafe(24)`` (32 chars)."""
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    """Hash *token* into ``pbkdf2$<iter>$<salt b64>$<hash b64>``."""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, ITERATIONS)
    return "$".join(
        (
            _SCHEME,
            str(ITERATIONS),
            base64.b64encode(salt).decode("ascii"),
            base64.b64encode(digest).decode("ascii"),
        )
    )


def verify_token(token: str, stored: str) -> bool:
    """True when *token* hashes to *stored*; malformed input is False.

    Only a well-formed record reaches the comparison — and that one is
    constant time over the recomputed digest, so neither a wrong
    password nor a tampered record leaks how far the check got.
    """
    if not isinstance(stored, str):
        return False
    parts = stored.split("$")
    if len(parts) != 4 or parts[0] != _SCHEME:
        return False
    try:
        iterations = int(parts[1])
        salt = base64.b64decode(parts[2], validate=True)
        digest = base64.b64decode(parts[3], validate=True)
    except ValueError:  # covers binascii.Error for bad base64
        return False
    if iterations <= 0 or not digest:
        return False
    computed = hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(computed, digest)


def auth_path(config_dir: Path) -> Path:
    """The auth.json path inside *config_dir*."""
    return Path(config_dir) / "auth.json"


def load_owner_hash(config_dir: Path) -> str | None:
    """The stored ownerToken hash; None when missing, corrupt or empty."""
    try:
        data = json.loads(auth_path(config_dir).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    stored = data.get("ownerToken")
    return stored if isinstance(stored, str) and stored else None


def save_owner_token(config_dir: Path, token: str) -> None:
    """Hash *token* and atomically write it to auth.json.

    The directory is locked down first (secure_dir); the write itself
    goes through files.write.atomic_write, so a crash can never leave a
    half-written credential file behind.
    """
    secure_dir(Path(config_dir))
    payload = json.dumps({"ownerToken": hash_token(token)}, ensure_ascii=False) + "\n"
    atomic_write(str(auth_path(config_dir)), payload.encode("utf-8"))


def ensure_owner_token(config_dir: Path) -> tuple[str, bool]:
    """The owner credential, creating one when none is stored yet.

    Returns ``(token, True)`` for a freshly generated password — the
    one moment the plaintext exists — and ``(stored_hash, False)``
    when auth.json already holds one: the plaintext is unrecoverable
    and never needed again, so only the hash is handed back.
    """
    stored = load_owner_hash(config_dir)
    if stored is not None:
        return stored, False
    token = generate_token()
    save_owner_token(config_dir, token)
    return token, True
