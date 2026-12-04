"""The first-run setup wizard (design §5.11, Task 28).

The wizard UI is :class:`WizardScreen` — a single modal screen with
language, connect mode, port, workspace roots, and — for ``public``
mode — the public base URL, with a live preview of the MCP URL.  The
same screen serves both entry points: :class:`SetupWizard` runs it as
a whole app (first-run ``gwb init``), and the main screen pushes it
for ``#edit``.  Saving validates every field; only a fully valid
result finishes the screen, and the caller persists it and generates
the owner password (shown exactly once).
"""

from __future__ import annotations

from pathlib import Path

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DirectoryTree, Input, Label, RadioButton, RadioSet, Select, Static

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
        return f"https://<machine>.{machine_hint}.ts.net/mcp"
    if connect == "cloudflare":
        return "https://<random>.trycloudflare.com/mcp"
    root = (base_url or "https://<public-host>").rstrip("/")
    return f"{root}/mcp"


class _FolderTree(DirectoryTree):
    """DirectoryTree showing only folders."""

    def filter_paths(self, paths):
        return [p for p in paths if p.is_dir()]


class FolderPickerScreen(ModalScreen[str | None]):
    """Modal folder picker returning the selected directory path."""

    CSS = """
    FolderPickerScreen { padding: 1 2; }
    #folder-tree { height: 1fr; border: solid gray; margin-bottom: 1; }
    #picker-buttons { height: auto; }
    #picker-buttons Button { margin-right: 1; }
    """

    def __init__(self, lang: str, start: Path | None = None) -> None:
        super().__init__()
        self._lang = lang
        self._start = start if start and start.is_dir() else Path.home()
        self._selected: Path = self._start

    def compose(self) -> ComposeResult:
        yield _FolderTree(self._start, id="folder-tree")
        with Horizontal(id="picker-buttons"):
            yield Button(t("tui.ok", self._lang), id="pick-ok", variant="primary")
            yield Button(t("tui.cancel", self._lang), id="pick-cancel")

    def on_directory_tree_directory_selected(
        self, event: DirectoryTree.DirectorySelected
    ) -> None:
        self._selected = event.path

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "pick-ok":
            self.dismiss(str(self._selected))
        elif event.button.id == "pick-cancel":
            self.dismiss(None)


class WizardScreen(ModalScreen[dict | None]):
    """The wizard form; ``dismiss(dict)`` with the validated settings."""

    CSS = """
    WizardScreen { padding: 0 2; }
    #error { color: red; height: auto; }
    #preview { color: green; padding-bottom: 1; }
    #buttons { height: auto; align-horizontal: left; }
    #buttons Button { margin-right: 1; }
    #ws-row { height: auto; }
    #ws-row Input { width: 1fr; }
    #browse { min-width: 10; width: auto; margin-left: 1; }
    """

    #: The UI language; switching it immediately re-labels everything.
    lang: reactive[str] = reactive("en")

    def __init__(self, prefill: dict | None = None) -> None:
        super().__init__()
        self._prefill = dict(prefill) if prefill else {}
        # lang is set via the reactive default + compose; assigning the
        # reactive here would fire watch_lang before any widgets exist.
        self.lang = "en"
        self._mode = self._prefill.get("connect") or "local"
        if self._mode not in _MODES:
            self._mode = "local"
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
                    RadioButton(mode, id=f"opt-{mode}", value=mode == self._mode)
                    for mode in _MODES
                ),
                id="connect",
            )
            yield Label(t("tui.port", self.lang), id="port-label")
            yield Input(str(self._port()), id="port")
            yield Label(t("tui.workspace", self.lang), id="workspace-label")
            with Horizontal(id="ws-row"):
                yield Input(self._workspace_text(), id="workspace")
                yield Button(t("tui.browse", self.lang), id="browse")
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

    def _current_mode(self) -> str:
        """The connect mode to save: the pressed radio wins.

        ``pressed_button`` is the RadioSet's own bookkeeping, so no
        mount-time auto-select or event ordering can clobber a
        prefilled mode; ``_mode`` (kept live by Changed events) is only
        the fallback for a set with nothing pressed at all.
        """
        pressed = self.query_one("#connect", RadioSet).pressed_button
        if pressed is not None and pressed.id:
            mode = pressed.id.removeprefix("opt-")
            if mode in _MODES:
                return mode
        return self._mode

    # --- reactive language --------------------------------------------------

    def watch_lang(self, lang: str) -> None:
        """Re-label everything when the language changes."""
        # Reactive watchers also fire during mount-time initialization,
        # before the widgets exist; compose already used the right
        # language, so there is nothing to do yet.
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
        self.query_one("#browse", Button).label = t("tui.browse", lang)

    # --- live preview --------------------------------------------------------

    def refresh_preview(self) -> None:
        """Recompute the MCP URL line from the current fields."""
        port = self._current_port()
        base = self.query_one("#base_url", Input).value.strip()
        machine_hint = self._tailnet_hint()
        self.preview_text = preview_url(self._mode, port, base, machine_hint)
        text = f"{t('tui.preview', self.lang)}: {self.preview_text}"
        if self._mode == "tailscale":
            text += f"\n{t('tui.tailscale_note', self.lang)}"
        self.query_one("#preview", Static).update(text)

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
            self._finish(None)
        elif event.button.id == "save":
            self._save()
        elif event.button.id == "browse":
            self.app.push_screen(
                FolderPickerScreen(self.lang), self._on_folder_picked
            )

    def _on_folder_picked(self, folder: str | None) -> None:
        if not folder:
            return
        ws_input = self.query_one("#workspace", Input)
        existing = [p.strip() for p in ws_input.value.split(";") if p.strip()]
        if folder not in existing:
            existing.append(folder)
        ws_input.value = ";".join(existing)

    def _fail(self, message: str) -> None:
        self.error_text = message
        self.query_one("#error", Static).update(message)

    def _save(self) -> None:
        """Validate everything; only a fully valid result finishes."""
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
        mode = self._current_mode()
        base_url = None
        if mode == "public":
            base_url = self.query_one("#base_url", Input).value.strip().rstrip("/")
            if not base_url.startswith("https://"):
                self._fail(t("tui.https_bad", self.lang, url=base_url))
                return
        self._finish(
            {
                "language": self.lang,
                "connect": mode,
                "listenPort": port,
                "workspace": workspace,
                "publicBaseUrl": base_url,
            }
        )

    def _finish(self, result: dict | None) -> None:
        """End the wizard with *result* (a dict, or None when cancelled).

        Pushed over another screen (the main screen's #edit), dismiss
        hands the result to the push callback; as the app's only screen
        (first-run setup), the app itself exits with it, which is the
        value ``run_async()`` returns to gwb.tui.runner.
        """
        stack = self.app.screen_stack
        if len(stack) > 1 and stack[-1] is self:
            self.dismiss(result)
        else:
            self.app.exit(result)


class SetupWizard(App[dict | None]):
    """First-run wrapper: the wizard screen as the whole app.

    A finished screen ends in ``app.exit(result)``, so ``run_setup``'s
    ``await app.run_async()`` keeps returning the validated settings
    (or None for a cancel) exactly as before.
    """

    def __init__(self, prefill: dict | None = None) -> None:
        super().__init__()
        self._wizard = WizardScreen(prefill)

    def get_default_screen(self) -> Screen:
        """The wizard screen is the app's one and only screen."""
        return self._wizard

    @property
    def preview_text(self) -> str:
        """The wizard screen's current preview line."""
        return self._wizard.preview_text

    @property
    def error_text(self) -> str:
        """The wizard screen's current validation error."""
        return self._wizard.error_text
