"""Windows Toast notification helper for pending command approvals."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from html import escape

_APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"


def build_toast_script(approval_id: str, command: str, web_url: str) -> str:
    """PowerShell script that pops a Windows Toast linking to *web_url*."""
    snippet = command.strip().replace("\r", " ").replace("\n", " ")
    if len(snippet) > 120:
        snippet = snippet[:117] + "..."
    title = escape(f"gwb: Approval required ({approval_id})")
    body = escape(snippet)
    url = escape(web_url)
    xml = (
        f'<toast activationType="protocol" launch="{url}">'
        "<visual><binding template=\"ToastGeneric\">"
        f"<text>{title}</text>"
        f"<text>{body}</text>"
        "</binding></visual>"
        "</toast>"
    )
    # Single-quoted PowerShell literal: double any embedded single quotes.
    ps_xml = xml.replace("'", "''")
    return (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null; "
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$doc.LoadXml('{ps_xml}'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $doc; "
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_APP_ID}').Show($toast)"
    )


def _send_sync(approval_id: str, command: str, web_url: str) -> None:
    script = build_toast_script(approval_id, command, web_url)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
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
            timeout=8,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        logging.getLogger(__name__).debug("Toast notification failed", exc_info=True)


def notify_approval(approval_id: str, command: str, web_url: str) -> None:
    """Fire-and-forget Windows Toast notification for a pending approval."""
    if sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    threading.Thread(
        target=_send_sync,
        args=(approval_id, command, web_url),
        name="gwb-toast",
        daemon=True,
    ).start()
