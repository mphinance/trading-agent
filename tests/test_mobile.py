"""``trading-agent mobile`` against a fake ``hermes`` (a shell script in tmp_path) and a fake port probe.

No network and no real pairing: the fake records its argv and prints a made-up pairing code that reaches it
only through the environment, so the code exists in no file unless the command under test writes one."""
from __future__ import annotations

import os
import random
import string
from pathlib import Path

import pytest

from trading_agent import cli, mobile
from trading_agent.wizard.screens import INSTALL_CMD

FAKE_HERMES = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_RECORD"
echo "fake pairing code: $FAKE_CODE"
exit "${FAKE_RC:-0}"
"""
API, RELAY = mobile.DEFAULT_API_PORT, mobile.DEFAULT_RELAY_PORT


class Box:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.root, self.mp = tmp_path, monkeypatch
        self.bin, self.home, self.hermes_home = tmp_path / "bin", tmp_path / "home", tmp_path / "hermes"
        self.cwd, self.tmp, self.record = tmp_path / "cwd", tmp_path / "tmp", tmp_path / "argv.txt"
        for d in (self.bin, self.home, self.hermes_home, self.cwd, self.tmp):
            d.mkdir()
        self.code = "".join(random.SystemRandom().choice(string.ascii_uppercase + string.digits) for _ in range(24))
        # setenv, not a swapped os.environ: the child process must inherit these.
        for name, value in {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": self.home, "HERMES_HOME": self.hermes_home,
                            "XDG_CONFIG_HOME": self.home / ".config", "TMPDIR": self.tmp,
                            "FAKE_RECORD": self.record, "FAKE_CODE": self.code}.items():
            monkeypatch.setenv(name, str(value))
        for name in ("API_SERVER_PORT", "RELAY_PORT", "FAKE_RC"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(self.cwd)
        self.probed: list[int] = []
        self.listening(API, RELAY)

    def install_hermes(self) -> None:
        exe = self.bin / "hermes"
        exe.write_text(FAKE_HERMES)
        exe.chmod(0o755)

    def listening(self, *ports: int) -> None:
        def connect(host, port, timeout):
            assert host == "127.0.0.1"
            self.probed.append(port)
            return port in ports
        self.mp.setattr(mobile, "tcp_connect", connect)

    def argv(self) -> list[str] | None:
        """What the fake hermes was called with, or None if it never ran."""
        return self.record.read_text().splitlines() if self.record.exists() else None

    def files(self) -> set[Path]:
        return {p for p in self.root.rglob("*") if p.is_file()}


@pytest.fixture
def box(tmp_path, monkeypatch):
    return Box(tmp_path, monkeypatch)


def run(capfd, *argv):
    rc = cli.main(["mobile", *argv])
    got = capfd.readouterr()
    return rc, got.out, got.err


# ---------------------------------------------------------------- hermes present or absent

def test_without_hermes_it_prints_the_install_line_and_writes_nothing(box, capfd):
    before = box.files()
    rc, out, err = run(capfd)
    assert rc == 1 and INSTALL_CMD in err and out == ""
    assert box.probed == [], "no port is probed when there is nothing to pair with"
    assert box.files() == before


def test_a_hermes_outside_path_is_never_run(box, capfd):
    """Presence means PATH: a hermes sitting in a guessed directory is not picked up and run."""
    local = box.home / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "hermes").write_text(FAKE_HERMES)
    (local / "hermes").chmod(0o755)
    rc, _out, err = run(capfd)
    assert rc == 1 and INSTALL_CMD in err and box.argv() is None


def test_with_hermes_and_both_ports_up_it_runs_hermes_pair_with_no_extra_flags(box, capfd):
    box.install_hermes()
    rc, out, err = run(capfd)
    assert rc == 0 and err == ""
    assert box.argv() == ["pair"]
    assert sorted(box.probed) == [API, RELAY]
    lines = out.splitlines()
    assert "Hermes-Relay, on Google Play" in lines[0]                      # one line naming the app
    assert "scan the QR code" in lines[1]                                  # one line saying what to scan
    assert "--register-code" in lines[2] and "six characters" in lines[2]  # the manual-code fallback
    assert lines[3] == f"fake pairing code: {box.code}", "hermes pair's own output follows, in the same stream"


# ---------------------------------------------------------------- reachability: nothing is minted when down

def test_neither_port_up_prints_both_start_commands_and_never_runs_hermes(box, capfd):
    box.install_hermes()
    box.listening()
    before = box.files()
    rc, out, err = run(capfd)
    assert rc == 1 and out == ""
    assert mobile.API_START in err and mobile.RELAY_START in err
    assert str(API) in err and str(RELAY) in err and "no pairing code was made" in err
    assert box.argv() is None and box.files() == before


def test_relay_down_alone_stops_without_minting_and_points_at_no_relay(box, capfd):
    box.install_hermes()
    box.listening(API)
    rc, out, err = run(capfd)
    assert rc == 1 and out == ""
    assert mobile.RELAY_START in err and "--no-relay" in err and mobile.API_START not in err
    assert box.argv() is None


def test_relay_down_is_allowed_with_no_relay(box, capfd):
    box.install_hermes()
    box.listening(API)
    rc, out, _err = run(capfd, "--no-relay")
    assert rc == 0 and box.argv() == ["pair", "--no-relay"]
    assert box.probed == [API], "the relay is not even probed when it will not be used"
    assert "Hermes-Relay, on Google Play" in out


def test_no_relay_still_needs_the_chat_api(box, capfd):
    box.install_hermes()
    box.listening(RELAY)
    rc, _out, err = run(capfd, "--no-relay")
    assert rc == 1 and mobile.API_START in err and box.argv() is None


def test_relay_up_with_the_chat_api_down_pairs_and_says_chat_will_wait(box, capfd):
    box.install_hermes()
    box.listening(RELAY)
    rc, out, _err = run(capfd)
    assert rc == 0 and box.argv() == ["pair"]
    assert mobile.API_START in out and str(API) in out


# ---------------------------------------------------------------- flag pass-through, as the fake saw it

@pytest.mark.parametrize("flags, seen", [
    (["--ttl", "7d"], ["pair", "--ttl", "7d"]),
    (["--ttl", "never", "--no-qr"], ["pair", "--ttl", "never", "--no-qr"]),
    (["--no-qr", "--no-relay", "--ttl", "1y"], ["pair", "--ttl", "1y", "--no-relay", "--no-qr"]),
    (["--register-code", "AB12CD"], ["pair", "--register-code", "AB12CD"]),
    (["--register-code", "ab12cd", "--ttl", "1d"], ["pair", "--ttl", "1d", "--register-code", "ab12cd"]),
])
def test_flags_pass_through_as_separate_arguments(box, capfd, flags, seen):
    box.install_hermes()
    rc, _out, _err = run(capfd, *flags)
    assert rc == 0 and box.argv() == seen


def test_register_code_needs_the_relay_and_not_the_chat_api(box, capfd):
    box.install_hermes()
    box.listening(API)
    rc, _out, err = run(capfd, "--register-code", "AB12CD")
    assert rc == 1 and mobile.RELAY_START in err and box.argv() is None
    box.listening(RELAY)
    box.probed.clear()
    rc, out, _err = run(capfd, "--register-code", "AB12CD")
    assert rc == 0 and box.probed == [RELAY] and "scan" not in out


@pytest.mark.parametrize("bad", ["ABC", "ABCDEFG", "AB 2CD", "AB;2CD", "$(id)x", "ÀB12CD"])
def test_a_malformed_code_is_refused_before_anything_runs_and_is_not_echoed(box, capfd, bad):
    box.install_hermes()
    rc, out, err = run(capfd, "--register-code", bad)
    assert rc == 2 and box.argv() is None and box.probed == []
    assert bad not in out + err


@pytest.mark.parametrize("flags", [["--ttl", "5m"], ["--ttl", "7d; id"], ["--no-relay", "--register-code", "AB12CD"],
                                   ["--grants", "terminal=7d"], ["--png"]])
def test_unknown_or_conflicting_flags_are_a_usage_error_and_run_nothing(box, capfd, flags):
    box.install_hermes()
    rc, _out, _err = run(capfd, *flags)
    assert rc == 2 and box.argv() is None


def test_the_exit_code_of_hermes_pair_is_passed_on(box, capfd, monkeypatch):
    box.install_hermes()
    monkeypatch.setenv("FAKE_RC", "3")
    rc, _out, err = run(capfd)
    assert rc == 3 and "exit code 3" in err


def test_the_command_is_an_argument_list_with_the_found_path_first(box):
    exe = box.bin / "hermes"
    argv = mobile.pair_argv(exe, mobile.Options(ttl="30d", no_qr=True))
    assert argv == [str(exe), "pair", "--ttl", "30d", "--no-qr"] and all(isinstance(a, str) for a in argv)


# ---------------------------------------------------------------- ports come from the local config

def test_ports_follow_hermes_config_and_no_key_value_is_ever_shown(box, capfd, monkeypatch):
    box.install_hermes()
    secret = "sk-" + box.code
    (box.hermes_home / ".env").write_text(f"API_SERVER_KEY={secret}\nexport API_SERVER_PORT='9001'\n")
    monkeypatch.setenv("RELAY_PORT", "9002")
    box.listening()
    rc, out, err = run(capfd)
    assert rc == 1 and sorted(box.probed) == [9001, 9002]
    assert "9001" in err and "9002" in err and secret not in out + err
    # config.yaml wins over .env, as it does inside hermes pair
    (box.hermes_home / "config.yaml").write_text("platforms:\n  api_server:\n    extra:\n      port: 9003\n")
    box.probed.clear()
    run(capfd)
    assert sorted(box.probed) == [9002, 9003]


@pytest.mark.parametrize("junk", ["", "abc", "0", "70000", "-1"])
def test_a_junk_port_falls_back_to_the_default(box, capfd, monkeypatch, junk):
    box.install_hermes()
    (box.hermes_home / "config.yaml").write_text("- not\n- a mapping\n")
    monkeypatch.setenv("API_SERVER_PORT", junk)
    monkeypatch.setenv("RELAY_PORT", junk)
    rc, _out, _err = run(capfd)
    assert rc == 0 and sorted(box.probed) == [API, RELAY]


# ---------------------------------------------------------------- the pairing code is never kept

@pytest.mark.parametrize("flags", [[], ["--no-qr"], ["--no-relay"], ["--ttl", "1d"]])
def test_the_pairing_code_reaches_the_screen_once_and_no_file_at_all(box, capfd, flags):
    box.install_hermes()
    before = box.files()
    rc, out, err = run(capfd, *flags)
    assert rc == 0
    assert out.count(box.code) == 1 and box.code not in err, "printed by hermes pair only, never repeated"
    assert box.files() - before == {box.record}, "the command wrote no file (the record is the fake's own)"
    needle = box.code.encode()
    for path in box.files():
        assert needle not in path.read_bytes(), f"pairing code found in {path}"
    assert not any(box.tmp.iterdir()) and not any(box.cwd.iterdir())


def test_the_child_inherits_the_terminal_and_nothing_is_captured(box, monkeypatch):
    """Guards the no-capture rule at the source: the pairing output must never pass through this process."""
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(argv=argv, kwargs=kwargs)
        return type("Done", (), {"returncode": 0})()
    monkeypatch.setattr(mobile.subprocess, "run", fake_run)
    assert mobile._run_inherited(["hermes", "pair"]) == 0
    assert seen["argv"] == ["hermes", "pair"] and seen["kwargs"] == {"check": False}
