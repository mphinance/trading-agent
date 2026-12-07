"""``trading-agent doctor``: read-only health checks, each PASS, WARN or FAIL with the exact fix command.

Zero writes and no network. The only process started is ``hermes --version`` (through HermesCli, with its
allow-listed environment). Files are read with ``stat`` and plain reads; nothing is created, chmod-ed or
touched. Output carries names and paths, never a value from ``.env`` or ``config.yaml``.
"""
from __future__ import annotations

import os
import shlex
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from trading_agent.platform import Platform

Status = Literal["PASS", "WARN", "FAIL"]

GIB = 1024 ** 3
DISK_FAIL_BELOW = 1 * GIB
DISK_WARN_BELOW = 5 * GIB
EDIT = "${EDITOR:-nano} "


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    fix: str | None = None      # the exact command to run; set on every WARN and FAIL


def _q(path: Path | str) -> str:
    return shlex.quote(str(path))


def _printable(text: object) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in str(text))[:120]


# ---------------------------------------------------------------- Hermes

def check_hermes(platform: Platform) -> Check:
    from trading_agent.profile.hermes_cli import (
        UNREADABLE_VERSION, HermesCli, HermesNotBootstrapped, HermesUnavailable, parse_hermes_version,
    )
    from trading_agent.wizard.screens import HERMES_MIN_VERSION, INSTALL_CMD
    name = "Hermes installed"
    want = ".".join(map(str, HERMES_MIN_VERSION))
    try:
        exe = platform.which("hermes")
    except OSError:
        exe = None
    if exe is None:
        return Check(name, "FAIL", "hermes is not on PATH", INSTALL_CMD)
    try:
        line = HermesCli(platform).version()
    except HermesNotBootstrapped:
        return Check(name, "WARN", f"{exe}: found, data root not initialized yet",
                     "trading-agent setup")
    except (HermesUnavailable, OSError):
        return Check(name, "FAIL", f"{exe}: did not answer a version check", "hermes --version")
    shown = _printable(line)
    parsed = parse_hermes_version(line) if line != UNREADABLE_VERSION else None
    if parsed is None:
        return Check(name, "WARN", f"{exe}: version not readable ({shown})", "hermes --version")
    version, prerelease = parsed
    if version < HERMES_MIN_VERSION:
        return Check(name, "FAIL", f"{shown}: this tool needs Hermes {want} or newer", "hermes update")
    if prerelease:
        return Check(name, "WARN", f"{shown}: a pre-release", "hermes update")
    return Check(name, "PASS", shown)


# ---------------------------------------------------------------- profile files

def _regular_file(path: Path) -> os.stat_result | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def check_profile(platform: Platform, profile: str, pdir: Path) -> list[Check]:
    from trading_agent.profile.receipt import Receipt
    label = f"profile {profile}"
    if not pdir.is_dir():
        return [Check(f"{label}: folder", "FAIL", f"{pdir} does not exist",
                      f"trading-agent setup --profile {profile}")]
    out = [Check(f"{label}: folder", "PASS", str(pdir))]
    cfg = pdir / "config.yaml"
    if _regular_file(cfg) is None:
        out.append(Check(f"{label}: config.yaml", "FAIL", f"{cfg} is missing or not a regular file",
                         f"hermes profile update {profile} --force-config"))
    else:
        out.append(Check(f"{label}: config.yaml", "PASS", str(cfg)))
    soul = pdir / "SOUL.md"
    if _regular_file(soul) is None:
        out.append(Check(f"{label}: SOUL.md", "WARN", f"{soul} is missing or not a regular file",
                         f"hermes profile update {profile}"))
    else:
        out.append(Check(f"{label}: SOUL.md", "PASS", str(soul)))
    receipt = Receipt.path(platform, profile)
    if _regular_file(receipt) is None:
        out.append(Check(f"{label}: setup receipt", "WARN",
                         f"no receipt at {receipt}: `trading-agent undo` cannot remove this profile",
                         f"hermes profile delete {profile}"))
    else:
        out.append(Check(f"{label}: setup receipt", "PASS", str(receipt)))
    return out


def check_env_mode(profile: str, pdir: Path) -> Check:
    name = f"profile {profile}: .env permissions"
    env = pdir / ".env"
    try:
        st = env.lstat()
    except FileNotFoundError:
        return Check(name, "PASS", f"{env} does not exist (no keys saved)")
    except OSError:
        return Check(name, "FAIL", f"{env} could not be checked", f"ls -l {_q(env)}")
    if stat.S_ISLNK(st.st_mode):
        return Check(name, "FAIL", f"{env} is a symlink; keys belong in a regular file",
                     f"ls -l {_q(env)}")
    mode = stat.S_IMODE(st.st_mode)
    if mode != 0o600:
        return Check(name, "FAIL", f"{env} is {mode:04o}, should be 0600", f"chmod 600 {_q(env)}")
    return Check(name, "PASS", f"{env} is 0600")


# ---------------------------------------------------------------- MCP config

class DuplicateKey(Exception):
    def __init__(self, key: str) -> None:
        super().__init__("duplicate key")
        self.key = key


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping with the same key twice (PyYAML silently keeps the last)."""


def _no_duplicates(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise DuplicateKey(str(key))
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates)


def _abs_paths(server: dict) -> list[tuple[str, str]]:
    """(field, path) for every absolute local path the server entry names: command, cwd and args."""
    found = []
    for key in ("command", "cwd"):
        v = server.get(key)
        if isinstance(v, str) and v.startswith("/") and not v.startswith("//"):
            found.append((key, v))
    args = server.get("args")
    if isinstance(args, list):
        for a in args:
            if isinstance(a, str) and a.startswith("/") and not a.startswith("//"):
                found.append(("args", a))
    return found


def check_mcp(profile: str, pdir: Path, exists: Callable[[str], bool] = os.path.exists) -> Check:
    name = f"profile {profile}: MCP config"
    cfg = pdir / "config.yaml"
    fix = EDIT + _q(cfg)
    if _regular_file(cfg) is None:
        return Check(name, "WARN", f"{cfg} is missing, so there is no MCP config to check",
                     f"hermes profile update {profile} --force-config")
    try:
        doc = yaml.load(cfg.read_text(encoding="utf-8"), Loader=_StrictLoader)  # noqa: S506 (a SafeLoader)
    except DuplicateKey as exc:
        return Check(name, "FAIL", f"{cfg}: the name {_printable(exc.key)} appears twice in one mapping", fix)
    except (OSError, ValueError, yaml.YAMLError):
        return Check(name, "FAIL", f"{cfg} is not valid YAML", fix)
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        return Check(name, "FAIL", f"{cfg}: the top level is not a mapping", fix)
    servers = doc.get("mcp_servers")
    if servers is None:
        return Check(name, "PASS", "no mcp_servers entries")
    if not isinstance(servers, dict):
        return Check(name, "FAIL", f"{cfg}: mcp_servers is not a mapping", fix)
    problems = []
    for server, entry in servers.items():     # an exact duplicate name already failed in the loader
        if not isinstance(entry, dict):
            problems.append(f"{_printable(server)} is not a mapping")
            continue
        for field, path in _abs_paths(entry):
            if not exists(path):
                problems.append(f"{_printable(server)}: {field} {_printable(path)} does not exist")
    if problems:
        return Check(name, "FAIL", "; ".join(problems), fix)
    return Check(name, "PASS", f"{len(servers)} server(s): {', '.join(_printable(s) for s in servers)}")


# ---------------------------------------------------------------- disk

def check_disk(home: Path, usage: Callable[[str], object] | None = None) -> Check:
    name = "disk headroom (home)"
    try:
        free = int((usage or shutil.disk_usage)(str(home)).free)
    except (OSError, AttributeError, TypeError, ValueError):
        return Check(name, "WARN", f"could not read free space for {home}", f"df -h {_q(home)}")
    shown = f"{free / GIB:.1f} GiB free on {home}"
    fix = f"du -sh {_q(home)}/.[!.]* {_q(home)}/* 2>/dev/null | sort -h | tail -20"
    if free < DISK_FAIL_BELOW:
        return Check(name, "FAIL", f"{shown}; Hermes needs room for memories, logs and skills", fix)
    if free < DISK_WARN_BELOW:
        return Check(name, "WARN", shown, fix)
    return Check(name, "PASS", shown)


# ---------------------------------------------------------------- the run

def profiles_to_check(platform: Platform, profile: str | None) -> list[str]:
    from trading_agent.profile.hermes_cli import validate_profile_name
    from trading_agent.profile.receipt import Receipt
    if profile is not None:
        return [profile]
    names = []
    for n in Receipt.list_receipts(platform):
        try:
            validate_profile_name(n)
        except ValueError:
            continue
        names.append(n)
    return names


def run_checks(platform: Platform, profile: str | None = None, *,
               usage: Callable[[str], object] | None = None,
               exists: Callable[[str], bool] = os.path.exists) -> list[Check]:
    from trading_agent.profile.hermes_cli import HermesCli
    checks = [check_hermes(platform)]
    names = profiles_to_check(platform, profile)
    if not names:
        checks.append(Check("trader profile", "WARN", "no setup receipt found, so no profile to check",
                            "trading-agent setup"))
    hermes = HermesCli(platform)
    for name in names:
        pdir = hermes.profile_dir(name)
        found = check_profile(platform, name, pdir)
        checks += found
        if found[0].status != "FAIL":           # the folder exists
            checks += [check_env_mode(name, pdir), check_mcp(name, pdir, exists)]
    checks.append(check_disk(platform.home(), usage))
    return checks


def render(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        lines.append(f"{c.status:<4}  {c.name}: {c.detail}")
        if c.status != "PASS" and c.fix:
            lines.append(f"      fix: {c.fix}")
    fails = sum(c.status == "FAIL" for c in checks)
    warns = sum(c.status == "WARN" for c in checks)
    lines.append(f"{len(checks)} checks: {len(checks) - fails - warns} passed, {warns} warnings, {fails} failed")
    return "\n".join(lines)


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == "FAIL" for c in checks) else 0
