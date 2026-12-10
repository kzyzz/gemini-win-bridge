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


def _is_windows_dark_mode() -> bool:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return val == 0
    except OSError:
        return False


def _format_reason_short(reason: str) -> str:
    cat, _, detail = reason.partition(":")
    labels = {
        "delete": "删除文件/目录",
        "git": "高危 Git 操作",
        "dynamic": "脚本或动态命令",
        "disk": "磁盘底层操作",
        "power": "电源/重启操作",
        "persistence": "持久化/自启修改",
        "parse": "复杂语法命令",
        "review": "审核模式拦截",
    }
    label = labels.get(cat.strip().lower())
    text = detail.strip() if label else reason.strip()
    if len(text) > 56:
        text = text[:53] + "..."
    return f"{label}（{text}）" if label and text else (label or text)


def _format_workspace_short(workspace: str | None) -> str:
    if not workspace:
        return "当前工作区"
    parts = [p for p in workspace.replace("/", "\\").split("\\") if p]
    if len(workspace) <= 44 or len(parts) <= 2:
        return workspace
    return f"{parts[0]}\\...\\{parts[-2]}\\{parts[-1]}"


def _show_tk_approval_dialog(
    *,
    title: str,
    summary: str | None = None,
    workspace: str,
    operation: str,
    reason: str,
) -> bool | None:
    import ctypes
    import tkinter as tk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    dark = _is_windows_dark_mode()
    bg = "#181a1f" if dark else "#f6f8fa"
    card = "#22252c" if dark else "#ffffff"
    code_bg = "#121418" if dark else "#f0f3f6"
    fg = "#e6edf3" if dark else "#1f2328"
    muted = "#9aa4b2" if dark else "#57606a"
    border = "#30363d" if dark else "#d0d7de"
    warn_bg = "#3b2316" if dark else "#fff8c5"
    warn_fg = "#f0b429" if dark else "#9a6700"
    accent = "#2f81f7" if dark else "#0969da"
    accent_hover = "#388bfd" if dark else "#0550ae"
    btn_bg = "#2d3139" if dark else "#eaeef2"
    btn_hover = "#3a3f4b" if dark else "#dce2e8"

    preview_limit = 180
    is_long = len(operation) > preview_limit or operation.count("\n") > 3
    short_op = operation[:preview_limit].rstrip() + ("..." if len(operation) > preview_limit else "")

    decision: list[bool | None] = [False]
    root = tk.Tk()
    root.title(title)
    root.configure(bg=bg)
    root.resizable(False, False)
    root.attributes("-topmost", True)

    font_ui = ("Microsoft YaHei UI", 10)
    font_title = ("Microsoft YaHei UI", 11, "bold")
    font_small = ("Microsoft YaHei UI", 9)
    font_code = ("Cascadia Code", 9)

    outer = tk.Frame(root, bg=bg, padx=16, pady=14)
    outer.pack(fill="both", expand=True)

    tk.Label(
        outer,
        text=summary or "需要确认以下操作",
        font=font_title,
        bg=bg,
        fg=fg,
        anchor="w",
        justify="left",
        wraplength=440,
    ).pack(fill="x", pady=(0, 8))

    panel = tk.Frame(
        outer,
        bg=card,
        highlightbackground=border,
        highlightthickness=1,
        padx=12,
        pady=10,
    )
    panel.pack(fill="both", expand=True)

    tk.Label(
        panel,
        text=f"原因：{reason}",
        font=font_small,
        bg=warn_bg,
        fg=warn_fg,
        padx=8,
        pady=4,
        anchor="w",
        justify="left",
        wraplength=420,
    ).pack(fill="x", pady=(0, 8))

    tk.Label(
        panel,
        text=f"工作区：{workspace}",
        font=font_small,
        bg=card,
        fg=muted,
        anchor="w",
    ).pack(fill="x", pady=(0, 6))

    cmd_box = tk.Text(
        panel,
        height=3,
        width=54,
        font=font_code,
        bg=code_bg,
        fg=fg,
        relief="flat",
        bd=0,
        padx=8,
        pady=6,
        wrap="word",
        highlightbackground=border,
        highlightthickness=1,
    )
    cmd_box.insert("1.0", short_op)
    cmd_box.configure(state="disabled")
    cmd_box.pack(fill="x")

    if is_long:
        expanded = [False]

        def _toggle() -> None:
            expanded[0] = not expanded[0]
            cmd_box.configure(state="normal")
            cmd_box.delete("1.0", "end")
            if expanded[0]:
                cmd_box.configure(height=8)
                cmd_box.insert("1.0", operation[:1500])
                toggle_btn.configure(text="收起")
            else:
                cmd_box.configure(height=3)
                cmd_box.insert("1.0", short_op)
                toggle_btn.configure(text=f"展开完整命令 ({len(operation)} 字)")
            cmd_box.configure(state="disabled")
            root.update_idletasks()

        toggle_btn = tk.Button(
            panel,
            text=f"展开完整命令 ({len(operation)} 字)",
            font=font_small,
            bg=card,
            fg=accent,
            activebackground=card,
            activeforeground=accent_hover,
            relief="flat",
            bd=0,
            pady=2,
            cursor="hand2",
            command=_toggle,
        )
        toggle_btn.pack(anchor="e", pady=(4, 0))

    btn_row = tk.Frame(outer, bg=bg)
    btn_row.pack(fill="x", pady=(12, 0))

    def _choose(val: bool) -> None:
        decision[0] = val
        root.destroy()

    deny_btn = tk.Button(
        btn_row,
        text="拒绝 (Esc)",
        font=font_ui,
        bg=btn_bg,
        fg=fg,
        activebackground=btn_hover,
        activeforeground=fg,
        relief="flat",
        bd=0,
        padx=14,
        pady=6,
        cursor="hand2",
        command=lambda: _choose(False),
    )
    deny_btn.pack(side="right", padx=(8, 0))

    allow_btn = tk.Button(
        btn_row,
        text="批准并执行",
        font=("Microsoft YaHei UI", 10, "bold"),
        bg=accent,
        fg="#ffffff",
        activebackground=accent_hover,
        activeforeground="#ffffff",
        relief="flat",
        bd=0,
        padx=16,
        pady=6,
        cursor="hand2",
        command=lambda: _choose(True),
    )
    allow_btn.pack(side="right")

    root.protocol("WM_DELETE_WINDOW", lambda: _choose(False))
    root.bind("<Escape>", lambda _e: _choose(False))

    root.update_idletasks()
    w = root.winfo_width()
    h = root.winfo_height()
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
    root.lift()
    root.focus_force()
    deny_btn.focus_set()
    root.mainloop()
    return decision[0]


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
    summary: str | None = None,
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
    clean_op = " ".join(operation.strip().split())
    clean_summary = " ".join(summary.strip().split())[:100] if summary else None
    short_reason = _format_reason_short(reason)
    ws_label = _format_workspace_short(workspace)
    approved: bool | None = None
    try:
        approved = await asyncio.to_thread(
            _show_tk_approval_dialog,
            title="GeminiWinBridge · 操作确认",
            summary=clean_summary,
            workspace=ws_label,
            operation=clean_op,
            reason=short_reason,
        )
    except Exception as ex:
        logging.getLogger(__name__).debug("tk approval dialog failed, falling back: %s", ex)
        snippet = clean_op[:220] + ("..." if len(clean_op) > 220 else "")
        body = (
            f"原因：{short_reason}\n"
            f"工作区：{ws_label}\n"
            f"操作：{snippet}\n\n"
            "点击「是」批准并执行，「否」拒绝。"
        )
        try:
            res = await asyncio.to_thread(
                _show_desktop_messagebox,
                "GeminiWinBridge · 操作确认",
                body,
            )
        except OSError as ex2:
            logging.getLogger(__name__).warning("desktop approval dialog failed: %s", ex2)
            return None
        if res == 0:
            return None
        approved = res == 6  # IDYES
    if approved is None:
        return None
    if audit is not None:
        audit.add(
            sid,
            "approval_desktop",
            {"operation": clean_op[:300], "reason": reason, "workspace": workspace},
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
