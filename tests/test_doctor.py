"""`trading-agent doctor`: read-only, no network, PASS/WARN/FAIL with a fix command, exit 1 on any FAIL."""
from __future__ import annotations

import json
import os
import socket
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from fakes import FakePlatform
from trading_agent import cli, doctor
from trading_agent.platform import RunResult

GOOD_VERSION = RunResult(0, "Hermes Agent v0.23.1 (2026.9.24)\n", "", False)
Usage = namedtuple("Usage", "total used free")
PLENTY = lambda _p: Usage(100 * doctor.GIB, 10 * doctor.GIB, 90 * doctor.GIB)   # noqa: E731


def make_profile(root: Path, name: str = "trader", *, env_mode: int | None = 0o600, config: str | None = None,
                 soul: bool = True, receipt: bool = True) -> Path:
    pdir = root / "hermes" / "profiles" / name
    pdir.mkdir(parents=True)
    (pdir / "config.yaml").write_text(config if config is not None else "model: x\n", encoding="utf-8")
    if soul:
        (pdir / "SOUL.md").write_text("# soul\n", encoding="utf-8")
    if env_mode is not None:
        env = pdir / ".env"
        env.write_text("ALPACA_API_KEY=sk-LEAK-value-123456\n", encoding="utf-8")
        env.chmod(env_mode)
    if receipt:
        rdir = root / "config" / "trading-agent" / "receipts"
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / f"{name}.json").write_text(json.dumps({"profile_name": name}), encoding="utf-8")
    return pdir


def plat(root: Path, *, hermes: bool = True, version: RunResult = GOOD_VERSION) -> FakePlatform:
    return FakePlatform(root / "home", environ={"HERMES_HOME": str(root / "hermes")},
                        which_map={"hermes": "/usr/local/bin/hermes"} if hermes else {},
                        run_results=[version], config_home=root / "config")


def by_name(checks, fragment):
    hits = [c for c in checks if fragment in c.name]
    assert len(hits) == 1, [c.name for c in checks]
    return hits[0]


def snapshot(root: Path) -> dict:
    return {str(p): (p.lstat().st_mode, p.lstat().st_size, p.lstat().st_mtime_ns)
            for p in sorted(root.rglob("*"))}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("doctor must not open a socket")
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


# ---------------------------------------------------------------- the happy path

def test_healthy_profile_all_pass_and_exit_0(tmp_path):
    make_profile(tmp_path)
    p = plat(tmp_path)
    checks = doctor.run_checks(p, usage=PLENTY)
    assert [c.status for c in checks] == ["PASS"] * len(checks), doctor.render(checks)
    assert doctor.exit_code(checks) == 0
    assert by_name(checks, "Hermes").detail.startswith("Hermes Agent v0.23.1")
    assert p.run_calls == [["/usr/local/bin/hermes", "--version"]]


def test_zero_writes_and_no_value_in_output(tmp_path):
    make_profile(tmp_path, env_mode=0o644, config="mcp_servers:\n  a:\n    command: /nope/bin/x\n")
    before = snapshot(tmp_path)
    out = doctor.render(doctor.run_checks(plat(tmp_path), usage=PLENTY))
    assert snapshot(tmp_path) == before
    assert "LEAK" not in out


# ---------------------------------------------------------------- Hermes

def test_hermes_missing_fails_with_install_command(tmp_path):
    from trading_agent.wizard.screens import INSTALL_CMD
    c = doctor.check_hermes(plat(tmp_path, hermes=False))
    assert c.status == "FAIL" and c.fix == INSTALL_CMD


def test_hermes_too_old_fails_with_update(tmp_path):
    c = doctor.check_hermes(plat(tmp_path, version=RunResult(0, "Hermes Agent v0.22.9\n", "", False)))
    assert c.status == "FAIL" and c.fix == "hermes update" and "0.23.0" in c.detail


def test_hermes_prerelease_warns(tmp_path):
    c = doctor.check_hermes(plat(tmp_path, version=RunResult(0, "Hermes Agent v0.24.0rc1\n", "", False)))
    assert c.status == "WARN" and c.fix == "hermes update"


def test_hermes_unanswered_fails(tmp_path):
    c = doctor.check_hermes(plat(tmp_path, version=RunResult(1, "", "boom", False)))
    assert c.status == "FAIL" and c.fix == "hermes --version"


def test_hermes_unreadable_version_warns(tmp_path):
    c = doctor.check_hermes(plat(tmp_path, version=RunResult(0, "something else\n", "", False)))
    assert c.status == "WARN" and c.fix == "hermes --version"


# ---------------------------------------------------------------- profile structure

def test_no_receipt_and_no_profile_flag_warns_with_setup(tmp_path):
    checks = doctor.run_checks(plat(tmp_path), usage=PLENTY)
    c = by_name(checks, "trader profile")
    assert c.status == "WARN" and c.fix == "trading-agent setup"
    assert doctor.exit_code(checks) == 0


def test_missing_profile_folder_fails(tmp_path):
    checks = doctor.run_checks(plat(tmp_path), "ghost", usage=PLENTY)
    c = by_name(checks, "profile ghost: folder")
    assert c.status == "FAIL" and c.fix == "trading-agent setup --profile ghost"
    assert not any(".env" in x.name for x in checks)
    assert doctor.exit_code(checks) == 1


def test_missing_config_yaml_fails(tmp_path):
    pdir = make_profile(tmp_path)
    (pdir / "config.yaml").unlink()
    checks = doctor.run_checks(plat(tmp_path), usage=PLENTY)
    c = by_name(checks, "trader: config.yaml")
    assert c.status == "FAIL" and c.fix == "hermes profile update trader --force-config"


def test_missing_soul_warns(tmp_path):
    make_profile(tmp_path, soul=False)
    c = by_name(doctor.run_checks(plat(tmp_path), usage=PLENTY), "SOUL.md")
    assert c.status == "WARN" and c.fix == "hermes profile update trader"


def test_missing_receipt_for_named_profile_warns(tmp_path):
    make_profile(tmp_path, "desk", receipt=False)
    c = by_name(doctor.run_checks(plat(tmp_path), "desk", usage=PLENTY), "setup receipt")
    assert c.status == "WARN" and c.fix == "hermes profile delete desk"


def test_every_receipt_profile_is_checked(tmp_path):
    make_profile(tmp_path, "trader")
    make_profile(tmp_path, "swing")
    names = {c.name.split(":")[0] for c in doctor.run_checks(plat(tmp_path), usage=PLENTY)}
    assert {"profile trader", "profile swing"} <= names


# ---------------------------------------------------------------- .env permissions

@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o700, 0o400])
def test_env_not_0600_fails_with_chmod(tmp_path, mode):
    pdir = make_profile(tmp_path, env_mode=mode)
    c = doctor.check_env_mode("trader", pdir)
    assert c.status == "FAIL" and c.fix == f"chmod 600 {pdir / '.env'}"
    assert f"{mode:04o}" in c.detail


def test_env_absent_passes(tmp_path):
    pdir = make_profile(tmp_path, env_mode=None)
    assert doctor.check_env_mode("trader", pdir).status == "PASS"


def test_env_symlink_fails(tmp_path):
    pdir = make_profile(tmp_path, env_mode=None)
    real = tmp_path / "elsewhere.env"
    real.write_text("X=1\n")
    real.chmod(0o600)
    (pdir / ".env").symlink_to(real)
    assert doctor.check_env_mode("trader", pdir).status == "FAIL"


# ---------------------------------------------------------------- MCP config

def test_mcp_duplicate_server_name_fails(tmp_path):
    pdir = make_profile(tmp_path, config=(
        "mcp_servers:\n  alpaca:\n    command: uvx\n  alpaca:\n    command: npx\n"))
    c = doctor.check_mcp("trader", pdir)
    assert c.status == "FAIL" and "alpaca" in c.detail and "twice" in c.detail
    assert c.fix == f"${{EDITOR:-nano}} {pdir / 'config.yaml'}"


def test_mcp_invalid_yaml_fails(tmp_path):
    pdir = make_profile(tmp_path, config="mcp_servers: [unclosed\n")
    assert doctor.check_mcp("trader", pdir).status == "FAIL"


def test_mcp_not_a_mapping_fails(tmp_path):
    pdir = make_profile(tmp_path, config="mcp_servers:\n  - a\n")
    assert doctor.check_mcp("trader", pdir).status == "FAIL"


def test_mcp_missing_absolute_paths_fail_and_present_ones_pass(tmp_path):
    real = tmp_path / "bin" / "server"
    real.parent.mkdir()
    real.write_text("")
    pdir = make_profile(tmp_path, config=(
        "mcp_servers:\n"
        f"  good:\n    command: {real}\n    args: [--flag, relative/path, 'https://x.example/']\n"
        "  bad:\n    command: /nope/bin/x\n    args: [/nope/data.json]\n    cwd: /nope/dir\n"))
    c = doctor.check_mcp("trader", pdir)
    assert c.status == "FAIL"
    for frag in ("command /nope/bin/x", "args /nope/data.json", "cwd /nope/dir"):
        assert frag in c.detail
    assert "good" not in c.detail


def test_mcp_clean_config_passes(tmp_path):
    pdir = make_profile(tmp_path, config=(
        "mcp_servers:\n  alpaca:\n    command: uvx\n    args: [alpaca-mcp-server]\n"
        "    env:\n      ALPACA_API_KEY: ${ALPACA_API_KEY}\n"
        "  remote:\n    url: https://mcp.example.com/mcp\n"))
    c = doctor.check_mcp("trader", pdir)
    assert c.status == "PASS" and "2 server(s)" in c.detail


def test_mcp_no_servers_passes(tmp_path):
    assert doctor.check_mcp("trader", make_profile(tmp_path)).status == "PASS"


# ---------------------------------------------------------------- disk

@pytest.mark.parametrize("free,status", [(90 * doctor.GIB, "PASS"), (3 * doctor.GIB, "WARN"),
                                         (200 * 1024 ** 2, "FAIL")])
def test_disk_headroom(tmp_path, free, status):
    c = doctor.check_disk(tmp_path, lambda _p: Usage(100 * doctor.GIB, 0, free))
    assert c.status == status
    if status != "PASS":
        assert c.fix and c.fix.startswith("du -sh ")


def test_disk_unreadable_warns(tmp_path):
    def boom(_p):
        raise OSError("no")
    c = doctor.check_disk(tmp_path, boom)
    assert c.status == "WARN" and c.fix == f"df -h {tmp_path}"


# ---------------------------------------------------------------- the command

def test_render_prints_fix_lines_only_for_non_pass():
    text = doctor.render([doctor.Check("a", "PASS", "ok", "never shown"),
                          doctor.Check("b", "FAIL", "bad", "do this")])
    assert "never shown" not in text and "      fix: do this" in text
    assert text.splitlines()[-1] == "2 checks: 1 passed, 0 warnings, 1 failed"


def test_cli_doctor_exit_codes(tmp_path, monkeypatch, capsys):
    pdir = make_profile(tmp_path)
    monkeypatch.setattr(cli, "_platform", lambda: plat(tmp_path))
    monkeypatch.setattr(doctor.shutil, "disk_usage", PLENTY)
    assert cli.main(["doctor"]) == 0
    assert "PASS" in capsys.readouterr().out
    (pdir / ".env").chmod(0o644)
    monkeypatch.setattr(cli, "_platform", lambda: plat(tmp_path))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert f"fix: chmod 600 {pdir / '.env'}" in out and "LEAK" not in out


def test_cli_doctor_rejects_a_bad_profile_name(capsys):
    assert cli.main(["doctor", "--profile", "../etc"]) == 2


def test_real_linux_platform_with_patched_which_and_subprocess(tmp_path, monkeypatch, capsys):
    """The production platform end to end: HOME is tmp_path, `hermes` is resolved by a patched shutil.which
    and answered by a patched subprocess.run; nothing real is found or started."""
    root = tmp_path
    make_profile(root)
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("HERMES_HOME", str(root / "hermes"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "config"))
    (root / "home").mkdir()
    calls = []
    monkeypatch.setattr("trading_agent.platform.shutil.which",
                        lambda name, path=None: "/fake/bin/hermes" if name == "hermes" else None)

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "Hermes Agent v0.23.1\n", "")
    monkeypatch.setattr("trading_agent.platform.subprocess.run", fake_run)
    monkeypatch.setattr(doctor.shutil, "disk_usage", PLENTY)
    before = snapshot(root)
    from trading_agent.platform import LinuxPlatform
    checks = doctor.run_checks(LinuxPlatform(), usage=PLENTY)
    assert doctor.exit_code(checks) == 0, doctor.render(checks)
    assert calls == [["/fake/bin/hermes", "--version"]]
    assert snapshot(root) == before
