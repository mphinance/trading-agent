"""``trading-agent mobile``: pair the Hermes-Relay phone app, by handing over to ``hermes pair``.

A thin wrapper. The pairing contract (QR payload, relay mint, manual code) belongs to ``hermes pair`` and is
not rebuilt here: this module finds ``hermes`` on PATH, checks that something is listening on the local chat
API port and relay port, then runs ``hermes pair`` with an argument list and lets it draw on the terminal.

It reads port numbers only. It never reads the API key, never captures what ``hermes pair`` prints (the child
inherits this terminal), and writes no file.
"""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from trading_agent.detect.binaries import locate_hermes
from trading_agent.detect.ports import LOOPBACK, tcp_connect
from trading_agent.platform import Platform

DEFAULT_API_PORT = 8642
DEFAULT_RELAY_PORT = 8767
TTL_CHOICES: tuple[str, ...] = ("1d", "7d", "30d", "90d", "1y", "never")
_TIMEOUT = 0.5

API_START = "hermes gateway run"
RELAY_START = "hermes relay start"

NO_HERMES = "Hermes is not installed (no `hermes` on PATH), so there is nothing to pair with. Install it first:\n  {cmd}"
NEITHER_UP = ("Nothing is listening on the chat API port ({api}) or the relay port ({relay}), so no pairing "
              "code was made. Start them, each in its own terminal, then run `trading-agent mobile` again:\n"
              "  {api_cmd}\n  {relay_cmd}")
RELAY_DOWN = ("Nothing is listening on the relay port ({relay}), so no pairing code was made. Start it, then "
              "run `trading-agent mobile` again:\n  {relay_cmd}\n"
              "For chat only, without the relay: trading-agent mobile --no-relay")
RELAY_DOWN_CODE = ("Nothing is listening on the relay port ({relay}), so the code was not registered. Start "
                   "it, then run the same command again:\n  {relay_cmd}")
API_DOWN = ("Nothing is listening on the chat API port ({api}), so no pairing code was made. Start it, then "
            "run `trading-agent mobile --no-relay` again:\n  {api_cmd}")
API_DOWN_NOTE = ("Note: nothing is listening on the chat API port ({api}), so chat will not connect until you "
                 "run: {api_cmd}")
BAD_CODE = "The code from the phone is six letters or digits."
APP = "The phone app is Hermes-Relay, on Google Play."
SCAN = "Open it and scan the QR code that `hermes pair` prints below. It holds a sign-in, so do not share a picture of it."
FALLBACK = ("Cannot scan? In the app, open Settings, Connection, Manual pairing code, then run: "
            "trading-agent mobile --register-code CODE (the six characters the phone shows).")
REGISTERING = "Registering the code from the phone with the relay. When it says it is done, tap Connect in the app."
PAIR_FAILED = ("`hermes pair` stopped with exit code {code}. If it said `pair` is not a command it knows, "
               "the Hermes-Relay plugin is not installed in Hermes.")
PAIR_NOT_RUN = "I could not run `hermes pair`."


@dataclass(frozen=True)
class Options:
    ttl: str | None = None
    no_relay: bool = False
    no_qr: bool = False
    register_code: str | None = None


def _port(value: object) -> int | None:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def _hermes_home(platform: Platform) -> Path:
    env = platform.environ().get("HERMES_HOME")
    return Path(env) if env else platform.home() / ".hermes"


def _config_port(platform: Platform, home: Path) -> int | None:
    """``platforms.api_server.extra.port`` (or ``.port``) from Hermes' config.yaml. Only that number is kept."""
    import yaml
    try:
        data = yaml.safe_load(platform.read_text(home / "config.yaml"))
        api = data["platforms"]["api_server"]
        return _port((api.get("extra") or {}).get("port") or api.get("port"))
    except Exception:  # noqa: BLE001 - a missing or odd config simply means "not set here"
        return None


def _dotenv_port(platform: Platform, home: Path) -> int | None:
    """``API_SERVER_PORT`` from Hermes' .env. Every other line is skipped unread: no value is kept or shown."""
    try:
        text = platform.read_text(home / ".env")
    except (OSError, UnicodeError):
        return None
    found = None
    for line in text.splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and name.strip() == "API_SERVER_PORT":
            found = _port(value.strip().strip("'\""))
    return found


def api_port(platform: Platform) -> int:
    """The chat API port, in the order ``hermes pair`` resolves it: config.yaml, Hermes' .env, environment, 8642."""
    home = _hermes_home(platform)
    return (_config_port(platform, home) or _dotenv_port(platform, home)
            or _port(platform.environ().get("API_SERVER_PORT")) or DEFAULT_API_PORT)


def relay_port(platform: Platform) -> int:
    """The relay port, as ``hermes pair`` resolves it: ``RELAY_PORT`` in the environment, else 8767."""
    return _port(platform.environ().get("RELAY_PORT")) or DEFAULT_RELAY_PORT


def pair_argv(exe: Path, opts: Options) -> list[str]:
    """The argument list for ``hermes pair``. A list, never a shell string; only these four flags pass through."""
    argv = [str(exe), "pair"]
    if opts.ttl:
        argv += ["--ttl", opts.ttl]
    if opts.register_code:
        return argv + ["--register-code", opts.register_code]
    if opts.no_relay:
        argv.append("--no-relay")
    if opts.no_qr:
        argv.append("--no-qr")
    return argv


def _run_inherited(argv: Sequence[str]) -> int:
    """Run with this process's own terminal: nothing is captured, so the QR and code go to the screen only."""
    sys.stdout.flush()
    sys.stderr.flush()
    return subprocess.run(list(argv), check=False).returncode  # noqa: S603 - argument list, no shell


def run(platform: Platform, opts: Options, *,
        connect: Callable[[str, int, float], bool] | None = None,
        runner: Callable[[Sequence[str]], int] | None = None,
        out: Callable[[str], None] = print,
        err: Callable[[str], None] = lambda text: print(text, file=sys.stderr)) -> int:
    """0 when ``hermes pair`` finished, 1 when nothing was started, else the exit code ``hermes pair`` gave."""
    from trading_agent.wizard.screens import INSTALL_CMD
    connect, runner = connect or tcp_connect, runner or _run_inherited
    code = opts.register_code
    if code is not None and not (len(code) == 6 and code.isascii() and code.isalnum()):
        err(BAD_CODE)           # the value itself is never echoed
        return 2
    exe = locate_hermes(platform)
    if exe is None:
        err(NO_HERMES.format(cmd=INSTALL_CMD))
        return 1
    api, relay = api_port(platform), relay_port(platform)
    # --no-relay never touches the relay, --register-code never touches the chat API: probe only what is used.
    api_up = code is None and connect(LOOPBACK, api, _TIMEOUT)
    relay_up = not opts.no_relay and connect(LOOPBACK, relay, _TIMEOUT)
    fmt = {"api": api, "relay": relay, "api_cmd": API_START, "relay_cmd": RELAY_START}
    if code is not None:
        if not relay_up:
            err(RELAY_DOWN_CODE.format(**fmt))
            return 1
    elif opts.no_relay:
        if not api_up:
            err(API_DOWN.format(**fmt))
            return 1
    elif not relay_up:
        err((RELAY_DOWN if api_up else NEITHER_UP).format(**fmt))
        return 1
    out(APP)
    if code is not None:
        out(REGISTERING)
    else:
        out(SCAN)
        out(FALLBACK)
        if not api_up:
            out(API_DOWN_NOTE.format(**fmt))
    try:
        rc = runner(pair_argv(exe, opts))
    except OSError:
        err(PAIR_NOT_RUN)
        return 1
    if rc != 0:
        err(PAIR_FAILED.format(code=rc))
    return rc
