"""Tunnel scenarios with fake binaries (no real tailscale/cloudflared).

The fakes are ``.cmd`` wrappers around little Python scripts in a
temp directory prepended to PATH — exactly the shape the real tools
have from ``resolve_binary``'s point of view: ``shutil.which`` finds
them through PATHEXT, and gwb hands the resolved path straight to
``subprocess``.  Every invocation is logged to ``calls.txt`` so the
command *order* is part of the contract (status → stale off → funnel
up → off again on stop), and the failure modes are driven by
environment variables the child inherits.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

from gwb.config import Config
from gwb.single_instance import is_pid_alive
from gwb.tunnels.base import TunnelError, hostname_of
from gwb.tunnels.cloudflare import start_cloudflare
from gwb.tunnels.manager import funnel_off_for, start_tunnel
from gwb.tunnels.tailscale import start_tailscale

#: Distinctive error the fake cloudflared prints before dying.
_CF_ERROR = "cloudflared fake failure: tunnel setup failed"

_FAKE_TAILSCALE = '''\
"""A fake tailscale CLI: dispatches subcommands, logs to calls.txt."""
import os
import sys

argv = sys.argv[1:]
log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.txt")
with open(log, "a", encoding="utf-8") as fh:
    fh.write(" ".join(argv) + "\\n")

if argv[:1] == ["status"]:
    if os.environ.get("FAKE_TS_LOGGED_OUT"):
        sys.stderr.write("tailscaled is not running\\n")
        sys.exit(1)
    sys.stdout.write(
        '{"Self": {"DNSName": "box.tail1234.ts.net."}, '
        '"BackendState": "Running"}'
    )
    sys.exit(0)
if argv[:1] == ["funnel"]:
    # FAKE_TS_FUNNEL_FAIL fails every funnel subcommand: the swallowed
    # "off" only records, while the start that follows is the failure
    # serve has to report to the user.
    if os.environ.get("FAKE_TS_FUNNEL_FAIL"):
        sys.stderr.write("funnel: cannot enable funnel (fake)\\n")
        sys.exit(1)
    sys.exit(0)
sys.exit(2)
'''

_FAKE_CLOUDFLARED = '''\
"""A fake cloudflared: prints its URL, then stays up until killed."""
import os
import sys
import time

argv = sys.argv[1:]
log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "calls.txt")
with open(log, "a", encoding="utf-8") as fh:
    fh.write(" ".join(argv) + "\\n")

if os.environ.get("FAKE_CF_FAIL"):
    sys.stderr.write("cloudflared fake failure: tunnel setup failed\\n")
    sys.exit(1)
print("INFO cloudflared starting", file=sys.stderr, flush=True)
print("INFO config loaded from flags", file=sys.stderr, flush=True)
print("| https://abc-def.trycloudflare.com |", file=sys.stderr, flush=True)
time.sleep(600)
'''


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    """Fake tailscale/cloudflared on PATH; the calls land in calls.txt.

    System32 stays on PATH so the tree kill (taskkill) and the ``.cmd``
    host (cmd.exe via %ComSpec%) keep working with the fake tools in
    front.
    """
    d = tmp_path / "bin"
    d.mkdir()
    (d / "fake_tailscale.py").write_text(_FAKE_TAILSCALE, encoding="utf-8")
    (d / "fake_cloudflared.py").write_text(_FAKE_CLOUDFLARED, encoding="utf-8")
    for name, script in (
        ("tailscale", "fake_tailscale"),
        ("cloudflared", "fake_cloudflared"),
    ):
        # The trailing hard ``exit`` carries the script's exit code
        # out of the .cmd even on machines whose cmd.exe AutoRun hook
        # (fnm and friends) fails under a trimmed PATH — without it a
        # success (0) can surface as 1 and every "ready" check breaks.
        (d / f"{name}.cmd").write_text(
            f'@"{sys.executable}" "%~dp0\\{script}.py" %*\r\n'
            "@exit %ERRORLEVEL%\r\n",
            encoding="utf-8",
        )
    monkeypatch.setenv(
        "PATH", str(d) + os.pathsep + os.environ["SystemRoot"] + r"\System32"
    )
    return d


def _drop_bins(monkeypatch) -> None:
    """PATH with no tailscale/cloudflared anywhere: System32 only."""
    monkeypatch.setenv("PATH", os.environ["SystemRoot"] + r"\System32")


def _calls(fake_bin) -> list[str]:
    """The logged command lines, in order."""
    path = fake_bin / "calls.txt"
    if not path.exists():
        return []
    return [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


# --- the manager: local / public / provider choice ------------------------------


async def test_start_tunnel_local_is_none():
    assert await start_tunnel(Config(connect="local"), 7676) is None


async def test_start_tunnel_public_is_static():
    tunnel = await start_tunnel(
        Config(connect="public", public_base_url="https://x.example"), 7676
    )
    assert tunnel.url == "https://x.example/mcp"
    assert tunnel.hostname == "x.example"
    tunnel.stop()  # a configured reverse proxy: nothing to stop


def test_hostname_of():
    assert hostname_of("https://a.b.ts.net/mcp") == "a.b.ts.net"


# --- tailscale funnel ------------------------------------------------------------


async def test_start_tailscale_success(fake_bin):
    tunnel = await start_tailscale(7676)
    assert tunnel.url == "https://box.tail1234.ts.net/mcp"
    assert tunnel.hostname == "box.tail1234.ts.net"
    assert _calls(fake_bin) == [
        "status --json",
        "funnel off",  # the stale-funnel teardown comes first
        "funnel --bg --yes 7676",
    ]
    tunnel.stop()
    assert _calls(fake_bin) == [
        "status --json",
        "funnel off",
        "funnel --bg --yes 7676",
        "funnel off",
    ]


async def test_start_tailscale_not_logged_in(fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_TS_LOGGED_OUT", "1")
    with pytest.raises(TunnelError) as caught:
        await start_tailscale(7676)
    assert "tailscale up" in caught.value.hint


async def test_start_tailscale_funnel_failed(fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_TS_FUNNEL_FAIL", "1")
    with pytest.raises(TunnelError) as caught:
        await start_tailscale(7676)
    assert "funnel" in caught.value.message
    assert caught.value.hint


async def test_start_tailscale_missing_binary(monkeypatch):
    _drop_bins(monkeypatch)
    with pytest.raises(TunnelError) as caught:
        await start_tailscale(7676)
    assert caught.value.hint == "winget install Tailscale.Tailscale"


# --- cloudflare quick tunnel ------------------------------------------------------


async def test_start_cloudflare_success(fake_bin):
    tunnel = await start_cloudflare(7676)
    try:
        assert tunnel.url == "https://abc-def.trycloudflare.com/mcp"
        assert tunnel.hostname == "abc-def.trycloudflare.com"
    finally:
        tunnel.stop()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if tunnel.proc.poll() is not None and not is_pid_alive(tunnel.proc.pid):
            break
        time.sleep(0.05)
    else:
        pytest.fail("cloudflared was still alive 5 s after stop()")
    assert tunnel.proc.poll() is not None
    assert not is_pid_alive(tunnel.proc.pid)


async def test_start_cloudflare_dies_before_url(fake_bin, monkeypatch):
    monkeypatch.setenv("FAKE_CF_FAIL", "1")
    with pytest.raises(TunnelError) as caught:
        await start_cloudflare(7676)
    assert _CF_ERROR in caught.value.message
    assert caught.value.hint == "winget install Cloudflare.cloudflared"


async def test_start_cloudflare_missing_binary(monkeypatch):
    _drop_bins(monkeypatch)
    with pytest.raises(TunnelError) as caught:
        await start_cloudflare(7676)
    assert caught.value.hint == "winget install Cloudflare.cloudflared"


# --- the gwb stop fallback --------------------------------------------------------


async def test_funnel_off_for_tailscale(fake_bin):
    funnel_off_for(Config(connect="tailscale"))
    assert _calls(fake_bin) == ["funnel off"]


async def test_funnel_off_for_local_runs_nothing(fake_bin):
    funnel_off_for(Config(connect="local"))
    assert _calls(fake_bin) == []
    assert not (fake_bin / "calls.txt").exists()
