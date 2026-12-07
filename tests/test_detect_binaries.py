from __future__ import annotations

from fakes import FakePlatform
from trading_agent.detect.binaries import AI_CLIS, detect_ai_clis


def by_name(findings, name):
    hits = [f for f in findings if f.names == (name,)]
    assert len(hits) == 1
    return hits[0]


def test_cli_found_via_known_path_not_on_path(tmp_path):
    exe = tmp_path / ".local" / "bin" / "claude"
    p = FakePlatform(tmp_path, files={exe: ""})
    f = by_name(detect_ai_clis(p), "claude")
    assert f.state == "present"
    assert f.where == str(exe)
    assert f.what.endswith("(found, not tested)")


def test_cli_missing_lists_looked_in(tmp_path):
    f = by_name(detect_ai_clis(FakePlatform(tmp_path)), "codex")
    assert f.state == "absent"
    assert f.where.startswith("Looked in:")
    for frag in (".local/bin", ".volta/bin", ".asdf/shims", "/opt/homebrew/bin", "PATH"):
        assert frag in f.where


def test_scan_runs_nothing(tmp_path):
    """Presence only: no login shell, no `--version`, no process at all."""
    exe = tmp_path / ".local" / "bin" / "codex"
    p = FakePlatform(tmp_path, environ={"SHELL": "/bin/bash"}, which_map={"claude": "/usr/bin/claude"},
                     files={exe: ""})
    findings = detect_ai_clis(p)
    assert p.run_calls == [] and "run" not in p.calls
    assert by_name(findings, "claude").where == "/usr/bin/claude"
    assert by_name(findings, "codex").where == str(exe)


def test_found_cli_has_no_version_and_says_not_tested(tmp_path):
    f = by_name(detect_ai_clis(FakePlatform(tmp_path, which_map={"claude": "/usr/bin/claude"})), "claude")
    assert f.what == "claude CLI (found, not tested)"


def test_path_wins_over_known_dirs(tmp_path):
    exe = tmp_path / ".local" / "bin" / "gemini"
    p = FakePlatform(tmp_path, which_map={"gemini": "/usr/local/bin/gemini"}, files={exe: ""})
    assert by_name(detect_ai_clis(p), "gemini").where == "/usr/local/bin/gemini"


def test_missing_cli_no_longer_claims_a_login_shell_lookup(tmp_path):
    f = by_name(detect_ai_clis(FakePlatform(tmp_path)), "agy")
    assert "login shell" not in f.where and f.where.startswith("Looked in: PATH")


def test_linux_which_walks_only_absolute_path_entries(tmp_path, monkeypatch):
    """The real PATH walk: an executable regular file with exactly the name, relative entries skipped."""
    import os
    from trading_agent.platform import LinuxPlatform
    good, rel = tmp_path / "bin", tmp_path / "cwd"
    good.mkdir()
    rel.mkdir()
    (good / "gemini").write_text("#!/bin/sh\n")
    (good / "gemini").chmod(0o755)
    (good / "codex").write_text("not executable")
    (good / "codex").chmod(0o644)
    (good / "claude").mkdir()                       # a directory is not a CLI
    (rel / "agy").write_text("#!/bin/sh\n")
    (rel / "agy").chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["cwd", str(good)]))
    lp = LinuxPlatform()
    assert lp.which("gemini") == good / "gemini"
    assert lp.which("codex") is None and lp.which("claude") is None
    assert lp.which("agy") is None                  # only in a relative PATH entry


def test_nvm_glob_found(tmp_path):
    root = tmp_path / ".nvm" / "versions" / "node"
    exe = root / "v20.1.0" / "bin" / "gemini"
    p = FakePlatform(tmp_path, files={exe: ""}, dirs={root: ["v20.1.0"]})
    assert by_name(detect_ai_clis(p), "gemini").where == str(exe)


def test_oserror_never_aborts(tmp_path):
    class P(FakePlatform):
        def list_dir(self, path):
            raise PermissionError("no")

        def path_exists(self, path):
            raise PermissionError("no")

    findings = detect_ai_clis(P(tmp_path))
    assert [f.names[0] for f in findings] == list(AI_CLIS)
    assert all(f.state == "absent" for f in findings)


def test_ai_cli_findings_are_reference_only(tmp_path):
    p = FakePlatform(tmp_path, which_map={"claude": "/usr/bin/claude"})
    findings = detect_ai_clis(p)
    assert findings
    assert all(f.kind == "ai-cli" and f.reusable == "reference-only" for f in findings)
