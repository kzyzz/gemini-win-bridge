"""The first-run setup wizard (design §5.11, Task 28).

A single-screen textual app: language, connect mode, port, workspace
roots, and — for ``public`` mode — the public base URL, with a live
preview of the MCP URL.  Saving validates every field; only a fully
valid result exits the app, and the caller persists it and generates
the owner password (shown exactly once).
"""

from __future__ import annotations

from pathlib import Path

from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.reactive import reactive
from textual.widgets import Button, Input, Label, RadioButton, RadioSet, Select, Static

from gwb.config import DEFAULT_PORT
from gwb.i18n import t

#: The four connect modes, in RadioSet order (local is the default).
_MODES = ("local", "tailscale", "cloudflare", "public")

#: The wizard's Select options for the UI language.
_LANGS = (("English", "en"), ("中文", "zh"))


def preview_url(connect: str, port: int, base_url: str, machine_hint: str) -> str:
    """The MCP URL line shown for the given settings.

    local is fully determined; tailscale/cloudflare get a placeholder
    that says the real address is decided when serve runs; public uses
    the entered base URL.
    """
    if connect == "local":
        return f"http://127.0.0.1:{port}/mcp"
    if connect == "tailscale":
        return f"https://<machine>{machine_hint}.ts.net/mcp"
    if connect == "cloudflare":
        return "https://<random>.trycloudflare.com/mcp"
    root = (base_url or "https://<public-host>").rstrip("/")
    return f"{root}/mcp"


class SetupWizard(App[dict | None]):
    """First-run wizard; ``exit(dict)`` with the validated settings."""

    CSS = """
    SetupWizard { padding: 0 2; }
    #error { color: red; height: auto; }
    #preview { color: green; padding-bottom: 1; }
    #buttons { height: auto; align-horizontal: left; }
    #buttons Button { margin-right: 1; }
    """

    #: The UI language; switching it immediately re-labels everything.
    lang: reactive[str] = reactive("en")

    def __init__(self, prefill: dict | None = None) -> None:
        super().__init__()
        self._prefill = dict(prefill) if prefill else {}
        # lang is set via the reactive default + compose; assigning the
        # reactive here would fire watch_lang before any screen exists.
        self.lang = "en"
        self._mode = self._prefill.get("connect") or "local"
        self.preview_text = ""
        self.error_text = ""

    # --- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        initial = self._prefill.get("language") or "en"
        yield Label(t("tui.wizard_title", initial), id="title")
        with Vertical():
            yield Label(t("tui.lang", self.lang), id="lang-label")
            yield Select(_LANGS, value=initial, id="lang")
            yield Label(t("tui.connect", self.lang), id="connect-label")
            yield RadioSet(
                *(
                    RadioButton(mode, id=f"opt-{mode}")
                    for mode in _MODES
                ),
                id="connect",
            )
            yield Label(t("tui.port", self.lang), id="port-label")
            yield Input(str(self._port()), id="port")
            yield Label(t("tui.workspace", self.lang), id="workspace-label")
            yield Input(self._workspace_text(), id="workspace")
            yield Label(t("tui.base_url", self.lang), id="base-url-label")
            yield Input(self._prefill.get("publicBaseUrl") or "", id="base_url")
            yield Static(id="preview")
            yield Static(id="error")
            with Vertical(id="buttons"):
                yield Button(t("tui.save", self.lang), id="save", variant="primary")
                yield Button(t("tui.cancel", self.lang), id="cancel")

    def on_mount(self) -> None:
        self.lang = self._prefill.get("language") or "en"
        self._sync_mode()
        self.refresh_preview()

    # --- helpers -----------------------------------------------------------

    def _port(self) -> int:
        try:
            return int(self._prefill.get("listenPort") or DEFAULT_PORT)
        except (TypeError, ValueError):
            return DEFAULT_PORT

    def _workspace_text(self) -> str:
        ws = self._prefill.get("workspace") or [str(Path.home())]
        if isinstance(ws, str):
            ws = [ws]
        return ";".join(ws)

    def _sync_mode(self) -> None:
        """Show #base_url only in public mode."""
        public = self._mode == "public"
        self.query_one("#base_url", Input).display = public
        self.query_one("#base-url-label", Label).display = public

    # --- reactive language --------------------------------------------------

    def watch_lang(self, lang: str) -> None:
        """Re-label everything when the language changes."""
        # Reactive watchers also fire during mount-time initialization,
        # before the screen stack exists; compose already used the
        # right language, so there is nothing to do yet.
        try:
            title = self.query_one("Label#title", Label)
        except Exception:
            return
        title.update(t("tui.wizard_title", lang))
        for wid, key in (
            ("lang-label", "tui.lang"),
            ("connect-label", "tui.connect"),
            ("port-label", "tui.port"),
            ("workspace-label", "tui.workspace"),
            ("base-url-label", "tui.base_url"),
        ):
            self.query_one(f"#{wid}", Label).update(t(key, lang))
        self.query_one("#save", Button).label = t("tui.save", lang)
        self.query_one("#cancel", Button).label = t("tui.cancel", lang)

    # --- live preview --------------------------------------------------------

    def refresh_preview(self) -> None:
        """Recompute the MCP URL line from the current fields."""
        port = self._current_port()
        base = self.query_one("#base_url", Input).value.strip()
        machine_hint = self._tailnet_hint()
        self.preview_text = preview_url(self._mode, port, base, machine_hint)
        self.query_one("#preview", Static).update(
            f"{t('tui.preview', self.lang)}: {self.preview_text}"
        )

    def _current_port(self) -> int:
        try:
            return int(self.query_one("#port", Input).value)
        except (TypeError, ValueError):
            return 0

    def _tailnet_hint(self) -> str:
        # The real tailnet name is only known from the daemon at serve
        # time; the preview shows the shape and the note below explains.
        return "<tailnet>"

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "lang" and event.value in ("en", "zh"):
            self.lang = event.value
        self.refresh_preview()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id == "connect":
            self._mode = _MODES[event.index]
            self._sync_mode()
        self.refresh_preview()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.refresh_preview()

    # --- buttons -------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.exit(None)
        elif event.button.id == "save":
            self._save()

    def _fail(self, message: str) -> None:
        self.error_text = message
        self.query_one("#error", Static).update(message)

    def _save(self) -> None:
        """Validate everything; only a fully valid result exits."""
        port = self._current_port()
        if not 1024 <= port <= 65535:
            self._fail(t("tui.port_bad", self.lang, port=port))
            return
        workspace = [
            part.strip()
            for part in self.query_one("#workspace", Input).value.split(";")
            if part.strip()
        ]
        bad = [w for w in workspace if not Path(w).is_dir()]
        if not workspace or bad:
            self._fail(t("tui.workspace_bad", self.lang, bad=";".join(bad)))
            return
        base_url = None
        if self._mode == "public":
            base_url = self.query_one("#base_url", Input).value.strip().rstrip("/")
            if not base_url.startswith("https://"):
                self._fail(t("tui.https_bad", self.lang, url=base_url))
                return
        self.exit(
            {
                "language": self.lang,
                "connect": self._mode,
                "listenPort": port,
                "workspace": workspace,
                "publicBaseUrl": base_url,
            }
        )
