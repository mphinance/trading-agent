from __future__ import annotations

import logging
from pathlib import Path

import pytest

from fakes import FakePlatform
from trading_agent.detect import mcp_files
from trading_agent.detect.mcp_files import McpParseError, detect_mcp_entries, parse_mcp_config

FIX = Path(__file__).parent / "fixtures" / "mcp"
ALLOWED = {"read_text", "path_exists", "home", "config_home", "environ"}


def fx(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def plat(tmp_path, **files):
    paths = {
        "code": tmp_path / ".claude.json",
        "desktop": tmp_path / ".config" / "Claude" / "claude_desktop_config.json",
    }
    return FakePlatform(tmp_path, files={paths[k]: v for k, v in files.items()})


def test_values_dropped_at_parse_boundary():
    entries = parse_mcp_config(fx("claude_code.json"))
    assert {e.server for e in entries} == {"alpaca", "remote", "projlocal"}
    for e in entries:
        assert "sk-LEAK" not in repr(e)
        assert "sk-LEAK" not in str(e)
        for v in vars(e).values():
            assert "sk-LEAK" not in repr(v)
    by = {e.server: e for e in entries}
    assert by["alpaca"].env_names == ("ALPACA_API_KEY", "ALPACA_SECRET_KEY")
    assert by["alpaca"].command == "uvx"
    assert by["alpaca"].transport == "stdio"
    assert by["remote"].header_names == ("Authorization",)
    assert by["projlocal"].env_names == ("PROJ_TOKEN",)


def test_url_host_only():
    e = {x.server: x for x in parse_mcp_config(fx("claude_code.json"))}["remote"]
    assert e.url_host == "mcp.example.invalid"
    assert e.transport == "http"


def test_unrelated_account_data_ignored():
    text = fx("claude_code.json")
    assert "someone@example.invalid" in text
    for e in parse_mcp_config(text):
        assert "someone" not in repr(e) and "secret-project-path" not in repr(e)


def test_findings_hold_no_values(tmp_path):
    p = plat(tmp_path, code=fx("claude_code.json"), desktop=fx("claude_desktop.json"))
    findings = detect_mcp_entries(p)
    present = {f.id: f for f in findings if f.state == "present"}
    assert "mcp:claude-code:alpaca" in present
    assert present["mcp:claude-code:alpaca"].names == (
        "alpaca", "ALPACA_API_KEY", "ALPACA_SECRET_KEY")
    assert "mcp:claude-desktop:tradier" in present
    for f in findings:
        assert "sk-LEAK" not in repr(f)
        assert "secret-project-path" not in repr(f)
        assert f.kind == "mcp-entry"


def test_malformed_file_is_unreadable_not_an_error(tmp_path):
    p = plat(tmp_path, code=fx("bad.json"))
    findings = detect_mcp_entries(p)
    f = next(x for x in findings if x.id == "mcp:claude-code")
    assert f.state == "unreadable"
    assert "alpaca" not in repr(f) and "ALPACA" not in repr(f) and "sk-LEAK" not in repr(f)


def test_error_messages_contain_no_values(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    bad = '{"mcpServers": {"x": {"env": {"K": "sk-LEAK"}}'  # truncated
    with pytest.raises(McpParseError) as ei:
        parse_mcp_config(bad)
    assert "sk-LEAK" not in str(ei.value) and "sk-LEAK" not in repr(ei.value)
    # no chained exception that could carry the document
    assert ei.value.__cause__ is None and ei.value.__context__ is None
    findings = detect_mcp_entries(plat(tmp_path, code=bad, desktop="sk-LEAK not json"))
    assert all("sk-LEAK" not in str(f) for f in findings)
    assert "sk-LEAK" not in caplog.text
    assert all("sk-LEAK" not in r.getMessage() and r.exc_info is None for r in caplog.records)


def test_deeply_nested_json_is_unreadable(tmp_path):
    p = plat(tmp_path, code="[" * 100000)
    f = next(x for x in detect_mcp_entries(p) if x.id == "mcp:claude-code")
    assert f.state == "unreadable"


def test_unreadable_when_read_fails(tmp_path):
    class Denied(FakePlatform):
        def read_text(self, path):
            self.calls.append("read_text")
            raise PermissionError("sk-LEAK denied")

    p = Denied(tmp_path, files={tmp_path / ".claude.json": "{}"})
    f = next(x for x in detect_mcp_entries(p) if x.id == "mcp:claude-code")
    assert f.state == "unreadable" and "sk-LEAK" not in repr(f)


def test_toml_reported_unreadable_not_supported(tmp_path, monkeypatch):
    src = mcp_files._Source("codex", "Codex CLI", lambda p: p.home() / "c.toml", "toml", True)
    monkeypatch.setattr(mcp_files, "SOURCES", (src,))
    p = FakePlatform(tmp_path, files={tmp_path / "c.toml": "[mcp_servers.x]\nenv={K='sk-LEAK'}"})
    (f,) = detect_mcp_entries(p)
    assert f.state == "unreadable" and "not supported yet" in f.what
    assert "read_text" not in p.calls


def test_missing_files_are_absent(tmp_path):
    findings = detect_mcp_entries(FakePlatform(tmp_path))
    assert findings and all(f.state == "absent" for f in findings)


def test_unverified_locations_absent_and_untouched(tmp_path):
    cursor = tmp_path / ".cursor" / "mcp.json"
    p = FakePlatform(tmp_path, files={cursor: fx("cursor.json")})
    findings = detect_mcp_entries(p)
    f = next(x for x in findings if x.id == "mcp:cursor")
    assert f.state == "absent"
    assert not any(x.id.startswith("mcp:cursor:") for x in findings)
    assert "cursorsrv" not in repr(findings)


def test_disabled_scan_returns_empty(tmp_path):
    p = plat(tmp_path, code=fx("claude_code.json"))
    assert detect_mcp_entries(p, enabled=False) == []
    assert "read_text" not in p.calls and "path_exists" not in p.calls
    assert p.calls == []


def test_never_writes(tmp_path):
    p = plat(tmp_path, code=fx("claude_code.json"), desktop=fx("bad.json"))
    before = dict(p.files)
    detect_mcp_entries(p)
    assert set(p.calls) <= ALLOWED
    assert p.run_calls == []
    assert p.files == before
    assert not any(tmp_path.iterdir())  # nothing created on disk


@pytest.mark.parametrize("cmd,expected", [
    ("npx --api-key sk-LEAK", "npx"),
    ("node --token=sk-LEAK", "node"),
    ("/opt/x y/bin/node --token=sk-a/b", "x"),
    ('"/opt/x y/bin/node" --token=sk-a/b', "node"),
    ("'/opt/x y/bin/node' --token=sk-a/b", "node"),
    ("   ", None),
    ('""', None),
])
def test_command_is_executable_token_only(tmp_path, cmd, expected):
    import json
    text = json.dumps({"mcpServers": {"s": {"command": cmd}}})
    (e,) = parse_mcp_config(text)
    assert e.command == expected
    assert "sk-" not in repr(e)
    findings = detect_mcp_entries(plat(tmp_path, code=text))
    assert all("sk-" not in repr(f) for f in findings)


def test_undecodable_file_is_unreadable_not_an_error(tmp_path):
    from trading_agent.platform import LinuxPlatform

    class Real(LinuxPlatform):
        def home(self):
            return tmp_path

        def config_home(self):
            return tmp_path / ".config"

    (tmp_path / ".claude.json").write_bytes(b'{"k": "sk-LEAK"}\xff\xfe\x80')
    findings = detect_mcp_entries(Real())
    f = next(x for x in findings if x.id == "mcp:claude-code")
    assert f.state == "unreadable"
    assert "sk-LEAK" not in repr(findings)


def test_unicode_error_from_fake_read_is_unreadable(tmp_path):
    class Bad(FakePlatform):
        def read_text(self, path):
            self.calls.append("read_text")
            raise UnicodeDecodeError("utf-8", b"sk-LEAK\xff", 7, 8, "bad")

    p = Bad(tmp_path, files={tmp_path / ".claude.json": "{}"})
    findings = detect_mcp_entries(p)
    f = next(x for x in findings if x.id == "mcp:claude-code")
    assert f.state == "unreadable" and "sk-LEAK" not in repr(findings)


def test_path_exists_error_isolated_to_one_source(tmp_path):
    class Flaky(FakePlatform):
        def path_exists(self, path):
            self.calls.append("path_exists")
            if path.name == ".claude.json":
                raise PermissionError("sk-LEAK")
            return super().path_exists(path)

    p = Flaky(tmp_path, files={
        tmp_path / ".config" / "Claude" / "claude_desktop_config.json": fx("claude_desktop.json")})
    findings = detect_mcp_entries(p)
    f = next(x for x in findings if x.id == "mcp:claude-code")
    assert f.state == "unreadable"
    assert any(x.id == "mcp:claude-desktop:tradier" and x.state == "present" for x in findings)
    assert "sk-LEAK" not in repr(findings)


# ---- Gemini CLI (~/.gemini/settings.json, mcpServers) and OpenCode (~/.config/opencode/opencode.json, mcp) ----

import dataclasses
import json

GEMINI = json.dumps({
    "theme": "dark", "apiKey": "sk-LEAK-gemini",
    "mcpServers": {
        "alpaca": {"command": "uvx", "args": ["alpaca-mcp-server", "--key", "sk-LEAK-arg"],
                   "env": {"ALPACA_API_KEY": "sk-LEAK-env"}, "cwd": "/srv/x"},
        "sse": {"url": "https://user:sk-LEAK-pw@sse.example.com/sse?token=sk-LEAK-q"},
        "streamy": {"httpUrl": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer sk-LEAK-h"}},
    },
})
OPENCODE = json.dumps({
    "$schema": "https://opencode.ai/config.json", "provider": {"x": {"options": {"apiKey": "sk-LEAK-oc"}}},
    "mcp": {
        "broker": {"type": "local", "command": ["/home/u/bin/uvx", "broker-mcp", "--token", "sk-LEAK-arg"],
                   "environment": {"BROKER_TOKEN": "sk-LEAK-env"}, "enabled": True},
        "remote": {"type": "remote", "url": "https://mcp.example.org/mcp?k=sk-LEAK-q",
                   "headers": {"X-Api-Key": "sk-LEAK-h"}},
    },
})


def _source(key):
    return next(s for s in mcp_files.SOURCES if s.key == key)


def test_gemini_cli_and_opencode_sources_are_registered_with_their_paths(tmp_path):
    p = FakePlatform(tmp_path)
    assert _source("gemini-cli").path(p) == tmp_path / ".gemini" / "settings.json"
    assert _source("opencode").path(p) == tmp_path / ".config" / "opencode" / "opencode.json"
    assert _source("gemini-cli").fmt == "json" and _source("opencode").fmt == "opencode"


@pytest.mark.parametrize("key,path", [("gemini-cli", ".gemini/settings.json"),
                                      ("opencode", ".config/opencode/opencode.json")])
def test_gemini_cli_and_opencode_stay_unread_until_verified(tmp_path, key, path):
    p = FakePlatform(tmp_path, files={tmp_path / path: GEMINI if key == "gemini-cli" else OPENCODE})
    findings = detect_mcp_entries(p)
    assert next(f for f in findings if f.id == f"mcp:{key}").state == "absent"
    assert "read_text" not in p.calls and "LEAK" not in repr(findings)


def test_gemini_cli_settings_parse_names_only():
    entries = {e.server: e for e in parse_mcp_config(GEMINI)}
    assert set(entries) == {"alpaca", "sse", "streamy"}
    assert entries["alpaca"].transport == "stdio" and entries["alpaca"].command == "uvx"
    assert entries["alpaca"].env_names == ("ALPACA_API_KEY",)
    assert entries["sse"].transport == "http" and entries["sse"].url_host == "sse.example.com"
    assert entries["streamy"].transport == "streamable-http" and entries["streamy"].url_host == "mcp.example.com"
    assert entries["streamy"].header_names == ("Authorization",)
    assert "LEAK" not in repr(entries)


def test_opencode_config_parse_names_only():
    entries = {e.server: e for e in parse_mcp_config(OPENCODE, "opencode")}
    assert set(entries) == {"broker", "remote"}
    assert entries["broker"].transport == "stdio" and entries["broker"].command == "uvx"
    assert entries["broker"].env_names == ("BROKER_TOKEN",)
    assert entries["remote"].transport == "http" and entries["remote"].url_host == "mcp.example.org"
    assert entries["remote"].header_names == ("X-Api-Key",)
    assert "LEAK" not in repr(entries)
    assert parse_mcp_config(OPENCODE) == []           # the mcpServers reader ignores OpenCode's `mcp`


@pytest.mark.parametrize("key,path,servers", [
    ("gemini-cli", ".gemini/settings.json", {"alpaca", "sse", "streamy"}),
    ("opencode", ".config/opencode/opencode.json", {"broker", "remote"}),
])
def test_gemini_cli_and_opencode_scan_once_verified(tmp_path, monkeypatch, key, path, servers):
    monkeypatch.setattr(mcp_files, "SOURCES", (dataclasses.replace(_source(key), verified=True),))
    p = FakePlatform(tmp_path, files={tmp_path / path: GEMINI if key == "gemini-cli" else OPENCODE})
    findings = detect_mcp_entries(p)
    assert {f.names[0] for f in findings} == servers
    assert all(f.state == "present" and f.id.startswith(f"mcp:{key}:") for f in findings)
    assert "LEAK" not in repr(findings) and set(p.calls) <= ALLOWED


def test_opencode_jsonc_comments_are_unreadable_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_files, "SOURCES", (dataclasses.replace(_source("opencode"), verified=True),))
    text = '{ // sk-LEAK-comment\n "mcp": {} }'
    p = FakePlatform(tmp_path, files={tmp_path / ".config/opencode/opencode.json": text})
    (f,) = detect_mcp_entries(p)
    assert f.state == "unreadable" and "LEAK" not in repr(f)
