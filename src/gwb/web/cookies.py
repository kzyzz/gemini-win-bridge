"""Owner cookie and CSRF token cryptography for the /web console (Task 25).

The login cookie is ``<expiry>.<nonce>.<hmac>`` keyed by
``sha256(owner_hash)`` — setting a new password therefore invalidates
every still-logged-in browser at once, without storing anything beyond
the hash that auth.json already holds.  The CSRF token is
``<nonce>.<hmac>`` keyed by a per-process secret: it must only be
unguessable within one server lifetime, because a restart hands out a
fresh secret and stale forms fail closed.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time

#: Cookie carrying the owner login ticket.
OWNER_COOKIE = "gwb_owner"
#: Cookie carrying the CSRF token the forms echo back.
CSRF_COOKIE = "gwb_csrf"
#: Login lifetime: twelve hours, after which re-login is required.
OWNER_MAX_AGE = 12 * 3600
#: Hex characters kept of each HMAC digest (128 bits).
_SIG_CHARS = 32
#: Bytes of fresh entropy per nonce.
_NONCE_BYTES = 8


def _key(owner_hash: str) -> bytes:
    """The signing key for *owner_hash*.

    Hashing (instead of signing with the raw hash string) keeps the key
    at a fixed 32 bytes; changing the password changes the hash and so
    kills every cookie signed under the old one.
    """
    return hashlib.sha256(owner_hash.encode("utf-8")).digest()


def sign(value: str, key: bytes) -> str:
    """The truncated HMAC-SHA256 of *value* under *key*, as lowercase hex."""
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:_SIG_CHARS]


def make_owner_cookie(owner_hash: str, now: float | None = None) -> str:
    """A fresh login cookie value ``<exp>.<nonce>.<sig>`` for *owner_hash*.

    ``exp`` is *now* plus :data:`OWNER_MAX_AGE`, truncated to whole
    seconds — the cookie value is dot-separated, so the expiry must not
    carry a fractional part of its own.  The random nonce makes every
    login distinguishable, and the expiry rides inside the signed part.
    """
    now = time.time() if now is None else now
    payload = f"{int(now + OWNER_MAX_AGE)}.{secrets.token_hex(_NONCE_BYTES)}"
    return f"{payload}.{sign(payload, _key(owner_hash))}"


def verify_owner_cookie(value: str | None, owner_hash: str, now: float | None = None) -> bool:
    """Whether *value* is a live, correctly signed cookie for *owner_hash*.

    Malformed input, a foreign key or a tampered nonce all fail the
    constant-time signature check, and an expiry at or before *now*
    fails the freshness check — no error, just False.
    """
    if not isinstance(value, str) or not value:
        return False
    parts = value.split(".")
    if len(parts) != 3:
        return False
    payload = f"{parts[0]}.{parts[1]}"
    if not hmac.compare_digest(sign(payload, _key(owner_hash)), parts[2]):
        return False
    try:
        exp = float(parts[0])
    except ValueError:
        return False
    now = time.time() if now is None else now
    return exp > now


def make_csrf_token(secret: bytes) -> str:
    """A fresh CSRF token ``<nonce>.<sig>`` under the process *secret*."""
    nonce = secrets.token_hex(_NONCE_BYTES)
    return f"{nonce}.{sign(nonce, secret)}"


def verify_csrf_token(value: str | None, secret: bytes) -> bool:
    """Whether *value* is a token this process's *secret* could have signed."""
    if not isinstance(value, str) or not value:
        return False
    nonce, sep, sig = value.partition(".")
    if not sep or not nonce or not sig:
        return False
    return hmac.compare_digest(sign(nonce, secret), sig)


def new_csrf_secret() -> bytes:
    """A fresh per-process CSRF secret: 32 random bytes.

    Generated once at serve startup; a restart invalidates every open
    form (fail closed) instead of keeping a secret on disk.
    """
    return secrets.token_bytes(32)


def cookie_header(
    name: str,
    value: str,
    max_age: int,
    *,
    secure: bool,
    path: str = "/web",
    delete: bool = False,
) -> str:
    """One ``Set-Cookie`` header value for *name*.

    Always ``Path=/web`` (the console never leaks the cookie elsewhere),
    ``HttpOnly`` (no script may read it) and ``SameSite=Strict`` (no
    cross-site request may carry it).  ``secure`` adds the ``Secure``
    flag for the HTTPS-only connect modes.  ``delete=True`` expires the
    cookie immediately with an empty value.
    """
    if delete:
        value, max_age = "", 0
    parts = [
        f"{name}={value}",
        f"Path={path}",
        "HttpOnly",
        "SameSite=Strict",
        f"Max-Age={max_age}",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)
