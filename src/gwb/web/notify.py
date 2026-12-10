"""Windows Toast notification helper (B-04).

Registers a per-user AppUserModelId under HKCU so Windows identifies
notifications as ``gemini-win-bridge`` (falling back to PowerShell's
AppId if registry registration fails), deduplicates by approval id,
throttles bursts to at most one toast per 10-second window (merging
suppressed approvals into a single summary toast), and records every
delivery outcome in the audit log plus ``last_toast_error()`` for
``/web``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from html import escape
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from gwb.runtime.audit import AuditLog

GWB_APP_ID = "gwb.bridge"
_APP_ID_REG_PATH = rf"Software\Classes\AppUserModelId\{GWB_APP_ID}"
_POWERSHELL_APP_ID = (
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
)
THROTTLE_SECONDS = 10.0

_lock = threading.Lock()
_seen_ids: set[str] = set()
_suppressed_ids: list[str] = []
_last_sent_at: float = 0.0
_summary_timer: threading.Timer | None = None
_last_error: str | None = None
_active_app_id: str = _POWERSHELL_APP_ID


def reset_toast_state() -> None:
    """Reset in-memory deduplication/throttle/error state (for tests)."""
    global _last_sent_at, _summary_timer, _last_error, _active_app_id
    with _lock:
        _seen_ids.clear()
        _suppressed_ids.clear()
        _last_sent_at = 0.0
        if _summary_timer is not None:
            _summary_timer.cancel()
            _summary_timer = None
        _last_error = None
        _active_app_id = _POWERSHELL_APP_ID


def last_toast_error() -> str | None:
    """Return the most recent Toast delivery error message, or None."""
    with _lock:
        return _last_error


def active_app_id() -> str:
    """Return the AppUserModelId currently used for Toast notifications."""
    with _lock:
        return _active_app_id


def is_app_id_registered() -> bool:
    """True when ``HKCU\\Software\\Classes\\AppUserModelId\\gwb.bridge`` exists."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APP_ID_REG_PATH):
            return True
    except OSError:
        return False


def ensure_app_id() -> str:
    """Register ``gwb.bridge`` in HKCU; fall back to PowerShell AppId on failure."""
    global _active_app_id
    if sys.platform != "win32":
        with _lock:
            _active_app_id = _POWERSHELL_APP_ID
        return _POWERSHELL_APP_ID
    try:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _APP_ID_REG_PATH) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "gemini-win-bridge")
            if getattr(sys, "frozen", False):
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, sys.executable)
        with _lock:
            _active_app_id = GWB_APP_ID
        return GWB_APP_ID
    except OSError as exc:
        logging.getLogger(__name__).debug("AppId registration failed: %s", exc)
        with _lock:
            _active_app_id = _POWERSHELL_APP_ID
        return _POWERSHELL_APP_ID


def _build_ps_toast(
    title: str, body: str, web_url: str, app_id: str, *, review: bool = False
) -> str:
    from xml.sax.saxutils import quoteattr

    target = quoteattr(web_url)
    action = (
        f'<actions><action content="查看审核" activationType="protocol" arguments={target}/></actions>'
        if review
        else ""
    )
    xml = (
        f'<toast activationType="protocol" launch={target}>'
        '<visual><binding template="ToastGeneric">'
        f"<text>{escape(title)}</text>"
        f"<text>{escape(body)}</text>"
        "</binding></visual>"
        f"{action}</toast>"
    )
    ps_xml = xml.replace("'", "''")
    ps_app = app_id.replace("'", "''")
    return (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$doc.LoadXml('{ps_xml}'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $doc; "
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{ps_app}').Show($toast)"
    )


def build_toast_script(
    approval_id: str,
    command: str,
    web_url: str,
    *,
    app_id: str | None = None,
) -> str:
    """PowerShell script that pops a Windows Toast linking to *web_url*."""
    snippet = command.strip().replace("\r", " ").replace("\n", " ")
    if len(snippet) > 120:
        snippet = snippet[:117] + "..."
    aid = app_id or active_app_id()
    return _build_ps_toast(
        f"gwb: Approval required ({approval_id})", snippet, web_url, aid, review=True
    )


def _send_script(
    script: str,
    *,
    label: str,
    audit: AuditLog | None = None,
) -> None:
    global _last_error
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=flags,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            with _lock:
                _last_error = err[:200]
            if audit is not None:
                audit.add("system", "toast_notify", {"label": label}, False, _last_error)
            return
        with _lock:
            _last_error = None
        if audit is not None:
            audit.add("system", "toast_notify", {"label": label}, True, "sent")
    except (OSError, subprocess.SubprocessError) as exc:
        err = str(exc) or type(exc).__name__
        with _lock:
            _last_error = err[:200]
        if audit is not None:
            audit.add("system", "toast_notify", {"label": label}, False, _last_error)
        logging.getLogger(__name__).debug("Toast notification failed", exc_info=True)


def _flush_suppressed(
    web_url: str,
    *,
    audit: AuditLog | None = None,
    sender: Callable[[str, str], None] | None = None,
) -> str | None:
    global _last_sent_at, _summary_timer
    with _lock:
        _summary_timer = None
        count = len(_suppressed_ids)
        if count == 0:
            return None
        _suppressed_ids.clear()
        _last_sent_at = time.monotonic()
        aid = _active_app_id
    script = _build_ps_toast(
        f"gwb: {count} pending approvals",
        "Open /web to review and approve pending requests.",
        web_url,
        aid,
    )
    if sender is not None:
        sender(script, f"summary:{count}")
    else:
        _send_script(script, label=f"summary:{count}", audit=audit)
    return script


def notify_approval(
    approval_id: str,
    command: str,
    web_url: str,
    *,
    audit: AuditLog | None = None,
    now: float | None = None,
    sender: Callable[[str, str], None] | None = None,
    force: bool = False,
) -> str | None:
    """Send or throttle a Windows Toast for *approval_id*.

    Returns the generated PowerShell script when sent synchronously (in
    tests with *sender*/*force*), ``"throttled"`` when queued into the
    10-second summary window, or ``None`` when deduplicated/skipped.
    """
    global _last_sent_at, _summary_timer
    if not force and (sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST")):
        return None

    cur = time.monotonic() if now is None else now
    with _lock:
        if approval_id in _seen_ids:
            return None
        _seen_ids.add(approval_id)
        if _last_sent_at > 0.0 and (cur - _last_sent_at) < THROTTLE_SECONDS:
            _suppressed_ids.append(approval_id)
            if _summary_timer is None and sender is None:
                delay = max(0.05, THROTTLE_SECONDS - (cur - _last_sent_at))
                timer = threading.Timer(
                    delay,
                    _flush_suppressed,
                    args=(web_url,),
                    kwargs={"audit": audit},
                )
                timer.daemon = True
                _summary_timer = timer
                timer.start()
            return "throttled"
        _last_sent_at = cur
        aid = _active_app_id

    script = build_toast_script(approval_id, command, web_url, app_id=aid)
    if sender is not None:
        sender(script, approval_id)
    else:
        threading.Thread(
            target=_send_script,
            args=(script,),
            kwargs={"label": approval_id, "audit": audit},
            name="gwb-toast",
            daemon=True,
        ).start()
    return script


def desktop_prompt_available() -> bool:
    """True when an interactive Windows desktop dialog can be shown."""
    if sys.platform != "win32":
        return False
    if os.environ.get("GWB_NO_DESKTOP_PROMPT") == "1" or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return True


def _show_desktop_messagebox(title: str, body: str) -> int:
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MessageBoxW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    user32.MessageBoxW.restype = ctypes.c_int
    # MB_YESNO (0x4) | MB_ICONWARNING (0x30) | MB_DEFBUTTON2 (0x100)
    # | MB_SETFOREGROUND (0x10000) | MB_TOPMOST (0x40000)
    flags = 0x00000004 | 0x00000030 | 0x00000100 | 0x00010000 | 0x00040000
    return int(user32.MessageBoxW(None, body, title, flags))


async def request_desktop_approval(
    *,
    operation: str,
    reason: str,
    workspace: str | None = None,
    audit: AuditLog | None = None,
    sid: str = "system",
) -> bool | None:
    """Show a native Windows Yes/No dialog and return the owner's decision.

    Returns ``True`` if approved, ``False`` if denied, or ``None`` if desktop
    prompting is unavailable (caller should fall back to ``/web`` approval).
    """
    if not desktop_prompt_available():
        return None
    snippet = operation.strip().replace("\r", " ").replace("\n", " ")
    if len(snippet) > 600:
        snippet = snippet[:597] + "..."
    ws_label = workspace or "(未指定)"
    body = (
        "Gemini 请求在你的电脑上执行需要确认的操作：\n\n"
        f"工作区：{ws_label}\n"
        f"操作 / 命令：{snippet}\n"
        f"拦截原因：{reason}\n\n"
        "点击「是(Y)」将立即批准并执行本次操作；\n"
        "点击「否(N)」将拒绝本次操作。"
    )
    try:
        res = await asyncio.to_thread(
            _show_desktop_messagebox,
            "GeminiWinBridge - 需要你确认",
            body,
        )
    except OSError as ex:
        logging.getLogger(__name__).warning("desktop approval dialog failed: %s", ex)
        return None
    if res == 0:
        return None
    approved = res == 6  # IDYES
    if audit is not None:
        audit.add(
            sid,
            "approval_desktop",
            {"operation": snippet[:300], "reason": reason, "workspace": workspace},
            approved,
            "desktop-approved" if approved else "desktop-denied",
        )
    return approved


def notify_message(
    title: str,
    body: str,
    web_url: str,
    *,
    audit: AuditLog | None = None,
    force: bool = False,
) -> None:
    """Send a one-off informational Windows Toast (e.g. turbo fallback)."""
    if not force and (sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST")):
        return
    script = _build_ps_toast(title, body, web_url, active_app_id())
    threading.Thread(
        target=_send_script,
        args=(script,),
        kwargs={"label": title, "audit": audit},
        name="gwb-toast",
        daemon=True,
    ).start()
