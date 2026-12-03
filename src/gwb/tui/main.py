"""The main TUI screen (design §5.11, Task 28).

Shows the local and public MCP addresses plus the /web console URL,
streams a spawned ``gwb serve`` subprocess into a RichLog, and offers
start/stop/edit/password/quit.  Any failure of the textual app itself
is handled by :mod:`gwb.tui.runner`, never here.

The serve child never writes into a pipe this app owns: its output
goes to a temp log file that an async tailer streams into the RichLog.
Closing the TUI therefore never breaks the child's stdout — "keep
running in background" stays safe on Windows.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, RichLog, Static

from gwb.auth import owner
from gwb.cli import _mcp_url
from gwb.config import Config, parse_config, save_config
from gwb.i18n import t
from gwb.single_instance import clear_pid, is_pid_alive, read_pid, stop_process
from gwb.tui.wizard import WizardScreen
from gwb.tunnels.manager import funnel_off_for


class _ConfirmQuit(ModalScreen[bool]):
    """Shown when quitting while the server is still running."""

    CSS = """
    _ConfirmQuit { align: center middle; }
    #box { padding: 1 2; border: solid; width: auto; height: auto; }
    #box Horizontal { height: auto; }
    #box Button { margin: 0 1; }
    """

    def __init__(self, lang: str) -> None:
        super().__init__()
        self._lang = lang

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Label(t("tui.running", self._lang))
            with Horizontal():
                yield Button(t("tui.stop_and_exit", self._lang), id="stop-exit", variant="warning")
                yield Button(t("tui.keep_running", self._lang), id="keep")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "stop-exit")


class _TokenScreen(ModalScreen[None]):
    """The owner password, shown exactly once."""

    CSS = """
    _TokenScreen { align: center middle; }
    #box { padding: 1 2; border: solid; width: auto; height: auto; }
    """

    def __init__(self, lang: str, token: str) -> None:
        super().__init__()
        self._lang = lang
        self._token = token

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Label(t("tui.token_shown", self._lang, token=self._token))
            yield Button(t("tui.ok", self._lang), id="ok")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self.dismiss(None)

    def on_key(self, event) -> None:
        if event.key == "escape":
            self.dismiss(None)


class GwbMain(App[None]):
    """The everyday screen: addresses, log output, and the five buttons."""

    CSS = """
    GwbMain { padding: 0 1; }
    #addr { height: auto; padding-bottom: 1; }
    #log { height: 1fr; border: solid; }
    #bar { height: auto; align-horizontal: left; }
    #bar Button { margin-right: 1; }
    """

    def __init__(self, cfg: Config, config_dir) -> None:
        super().__init__()
        self.cfg = cfg
        self.config_dir = config_dir
        self.proc: asyncio.subprocess.Process | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="addr")
        yield RichLog(id="log", markup=False, highlight=False)
        with Horizontal(id="bar"):
            yield Button(t("tui.start", self.cfg.language), id="start", variant="primary")
            yield Button(t("tui.stop", self.cfg.language), id="stop")
            yield Button(t("tui.edit", self.cfg.language), id="edit")
            yield Button(t("tui.password", self.cfg.language), id="password")
            yield Button(t("tui.quit", self.cfg.language), id="quit")

    def on_mount(self) -> None:
        self.title = t("tui.main_title", self.cfg.language)
        self.refresh_status()
        self.set_interval(2.0, self.refresh_status)

    # --- status / addresses ---------------------------------------------------

    def address_lines(self) -> str:
        """The top panel text: local, public and /web addresses."""
        lang = self.cfg.language
        info = read_pid(self._pid_path()) or {}
        local = f"http://127.0.0.1:{self.cfg.listen_port}/mcp"
        public = info.get("public_url")
        if isinstance(public, str) and public:
            public_line = public
        else:
            url, missing = _mcp_url(self.cfg)
            if self.cfg.connect == "local":
                public_line = t("tui.local_no_public", lang)
            else:
                public_line = url or t(missing or "tui.not_running", lang)
        web = f"http://127.0.0.1:{self.cfg.listen_port}/web"
        return (
            f"MCP:  {local}\n"
            f"Web:  {web}\n"
            f"Public: {public_line}"
        )

    def refresh_status(self) -> None:
        """Rewrite the address panel and the start/stop availability."""
        self.query_one("#addr", Static).update(self.address_lines())
        running = self._server_running()
        self.query_one("#start", Button).disabled = running
        self.query_one("#stop", Button).disabled = not running

    def _server_running(self) -> bool:
        info = read_pid(self._pid_path()) or {}
        pid = info.get("pid")
        return isinstance(pid, int) and is_pid_alive(pid)

    def _pid_path(self):
        return self.config_dir / "server.pid"

    def _log(self, line: str) -> None:
        self.query_one("#log", RichLog).write(line)

    # --- start ------------------------------------------------------------------

    async def _pump(self, proc: asyncio.subprocess.Process, path) -> None:
        """Tail the serve child's log file into the RichLog.

        The child writes to *path* (its own inherited handle), not to a
        pipe this app owns, so a TUI exit can never break its stdout:
        the tailer simply stops reading and the file is removed once
        the child is reaped.  Widget writes go through ``call_later``
        so they land on textual's message loop like any other event.
        """
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as tail:
                while True:
                    line = tail.readline()
                    if line:
                        self.call_later(self._log, line.rstrip("\n"))
                        continue
                    if proc.returncode is not None:
                        break
                    await asyncio.sleep(0.2)
            code = await proc.wait()
            self.call_later(
                self._log, t("tui.exit_code", self.cfg.language, code=code)
            )
        finally:
            self.proc = None
            try:
                os.remove(path)
            except OSError:
                pass
            self.call_later(self.refresh_status)

    async def _do_start(self) -> None:
        if self._server_running():
            return
        if getattr(sys, "frozen", False):
            argv = [sys.executable, "serve"]
        else:
            argv = [sys.executable, "-m", "gwb", "serve"]
        # The child's stdout/stderr must not be a pipe this app owns:
        # closing our end on exit would break the child's next write on
        # Windows.  A temp log file keeps the child safe for a
        # background exit and still feeds the RichLog via the tailer.
        fd, log_path = tempfile.mkstemp(prefix="gwb-serve-", suffix=".log")
        with os.fdopen(fd, "w", encoding="utf-8") as sink:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=sink,
                stderr=subprocess.STDOUT,
                cwd=os.getcwd(),
            )
        self._log(f"$ {' '.join(argv)}")
        asyncio.get_running_loop().create_task(self._pump(self.proc, log_path))
        self.refresh_status()

    # --- stop -------------------------------------------------------------------

    async def _do_stop(self) -> None:
        info = read_pid(self._pid_path()) or {}
        pid = info.get("pid")
        if isinstance(pid, int) and stop_process(pid):
            funnel_off_for(self.cfg)
            clear_pid(self._pid_path())
            self._log(t("cli.stopped", self.cfg.language))
        self.refresh_status()

    # --- edit / password / quit ---------------------------------------------------

    async def _do_edit(self) -> None:
        self.push_screen(
            WizardScreen(prefill=self.cfg.to_json()), self._on_wizard_result
        )

    def _on_wizard_result(self, result: dict | None) -> None:
        """The wizard screen finished; persist and adopt a non-None result.

        The wizard result carries only its own five keys, so it is
        merged over the current config (``self.cfg.to_json()``) before
        validation: keys the wizard never edits — ``shell``,
        ``listenHost``, ``holdMs`` and anything added later — survive
        the edit instead of silently reverting to their defaults.

        ``self.cfg`` is updated (not just the disk), so the banner's
        addresses reflect the saved settings immediately.
        """
        if result is not None:
            merged = self.cfg.to_json()
            merged.update(result)
            cfg = parse_config(merged)
            save_config(cfg)
            self.cfg = cfg
            self.refresh_status()

    async def _do_password(self) -> None:
        token, created = owner.ensure_owner_token(self.config_dir)
        if not created:
            # The stored value is only a hash; rotate so the owner
            # really gets a usable plaintext, shown exactly once.
            token = owner.generate_token()
            owner.save_owner_token(self.config_dir, token)
        self.push_screen(_TokenScreen(self.cfg.language, token))

    async def _quit(self) -> None:
        if self._server_running():
            self.push_screen(
                _ConfirmQuit(self.cfg.language), self._on_quit_choice
            )
        else:
            self.exit()

    async def _on_quit_choice(self, stop_first: bool | None) -> None:
        """Finish quitting: stop the server first when asked, then exit.

        Awaiting the stop matters because ``self.exit()`` tears the app
        down; the stop's taskkill and funnel cleanup must complete
        before the process goes away, or "stop and exit" would only stop.
        """
        if stop_first:
            await self._do_stop()
        self.exit()

    # --- events --------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "start":
            asyncio.get_running_loop().create_task(self._do_start())
        elif bid == "stop":
            asyncio.get_running_loop().create_task(self._do_stop())
        elif bid == "edit":
            asyncio.get_running_loop().create_task(self._do_edit())
        elif bid == "password":
            asyncio.get_running_loop().create_task(self._do_password())
        elif bid == "quit":
            asyncio.get_running_loop().create_task(self._quit())


def parse_result(result: dict) -> Config:
    """The wizard result dict back through the shared validation."""
    return parse_config(result)
