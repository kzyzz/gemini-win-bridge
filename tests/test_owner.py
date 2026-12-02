"""Tests for the owner credential store (D5): PBKDF2, never plaintext."""

from __future__ import annotations

import base64
import json
import re

import pytest

from gwb.auth.owner import (
    auth_path,
    ensure_owner_token,
    generate_token,
    hash_token,
    load_owner_hash,
    save_owner_token,
    verify_token,
)

TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32}")


def test_generate_token_shape():
    token = generate_token()
    assert TOKEN_RE.fullmatch(token)


def test_hash_token_format():
    stored = hash_token("secret")
    scheme, iterations, salt, digest = stored.split("$")
    assert scheme == "pbkdf2"
    assert int(iterations) == 200_000
    # both base64 fields decode cleanly
    base64.b64decode(salt, validate=True)
    base64.b64decode(digest, validate=True)


def test_verify_accepts_and_rejects():
    stored = hash_token("abc")
    assert verify_token("abc", stored)
    assert not verify_token("abd", stored)


# Building blocks for the malformed records below: valid base64 fields
# assembled with join, so each case stays readable at a glance.
_SALT = base64.b64encode(b"salt").decode()
_DIGEST = base64.b64encode(b"this").decode()


def _record(scheme: str, iterations: str, salt: str, digest: str) -> str:
    return "$".join((scheme, iterations, salt, digest))


@pytest.mark.parametrize(
    "stored",
    [
        "garbage",
        "",
        "plain-token-without-fields",
        _record("sha256", "200000", _SALT, _DIGEST),  # wrong scheme
        _record("pbkdf2", "abc", _SALT, _DIGEST),  # non-integer iterations
        _record("pbkdf2", "0", _SALT, _DIGEST),  # zero iterations
        _record("pbkdf2", "-5", _SALT, _DIGEST),  # negative iterations
        _record("pbkdf2", "200000", "!!!", _DIGEST),  # salt not base64
        _record("pbkdf2", "200000", _SALT, "???"),  # digest not base64
        "$".join(("pbkdf2", "200000", _SALT)),  # digest field missing
        _record("pbkdf2", "200000", _SALT, ""),  # empty digest
    ],
)
def test_verify_rejects_malformed(stored):
    assert not verify_token("abc", stored)


def test_hash_is_salted():
    assert hash_token("abc") != hash_token("abc")


def test_save_and_load_roundtrip(tmp_path):
    save_owner_token(tmp_path, "abc123")
    stored = load_owner_hash(tmp_path)
    assert stored is not None
    assert stored.startswith("pbkdf2$")
    assert verify_token("abc123", stored)
    assert not verify_token("abc124", stored)
    text = auth_path(tmp_path).read_text(encoding="utf-8")
    assert "abc123" not in text  # D5: no plaintext on disk
    assert json.loads(text) == {"ownerToken": stored}


def test_load_owner_hash_missing_corrupt_and_empty(tmp_path):
    assert load_owner_hash(tmp_path) is None
    auth_path(tmp_path).write_text("{oops", encoding="utf-8")
    assert load_owner_hash(tmp_path) is None
    auth_path(tmp_path).write_text('{"ownerToken": ""}', encoding="utf-8")
    assert load_owner_hash(tmp_path) is None


def test_ensure_owner_token_creates_once(tmp_path):
    token, created = ensure_owner_token(tmp_path)
    assert created is True
    assert TOKEN_RE.fullmatch(token)

    stored = load_owner_hash(tmp_path)
    assert stored is not None
    assert verify_token(token, stored)
    # auth.json holds the hash only — the plaintext never lands on disk
    assert token not in auth_path(tmp_path).read_text(encoding="utf-8")

    again, created_again = ensure_owner_token(tmp_path)
    assert created_again is False
    assert again == stored  # the same hash handed back, nothing rotated
