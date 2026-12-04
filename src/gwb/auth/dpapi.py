"""Windows DPAPI helpers for encrypting local OAuth token state."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class DPAPIError(OSError):
    """Raised when Windows DPAPI encryption or decryption fails."""


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _blob_from_bytes(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array[ctypes.c_ubyte]]:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _DATA_BLOB(len(data), buf), buf


def _bytes_from_blob(blob: _DATA_BLOB) -> bytes:
    try:
        if not blob.cbData or not blob.pbData:
            return b""
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        if blob.pbData:
            ctypes.windll.kernel32.LocalFree(blob.pbData)


def protect(data: bytes) -> bytes:
    """Encrypt *data* for the current Windows user via CryptProtectData."""
    if sys.platform != "win32":
        raise DPAPIError("DPAPI is only available on Windows")
    in_blob, _buf = _blob_from_bytes(data)
    out_blob = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise DPAPIError(f"CryptProtectData failed: {ctypes.GetLastError()}")
    return _bytes_from_blob(out_blob)


def unprotect(data: bytes) -> bytes:
    """Decrypt *data* protected by :func:`protect`."""
    if sys.platform != "win32":
        raise DPAPIError("DPAPI is only available on Windows")
    in_blob, _buf = _blob_from_bytes(data)
    out_blob = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise DPAPIError(f"CryptUnprotectData failed: {ctypes.GetLastError()}")
    return _bytes_from_blob(out_blob)
