"""Which AI CLIs are installed. Presence only: nothing is run during a scan.

The presence-only approach follows the TraderMatrix Desktop app (Apache-2.0, see THIRD_PARTY.md).
"""
from __future__ import annotations

from pathlib import Path

from trading_agent.findings import Finding
from trading_agent.platform import Platform

# Fixed allow-list: only these exact names are ever looked up.
AI_CLIS: tuple[str, ...] = ("claude", "codex", "gemini", "agy")


def known_binary_dirs(platform: Platform) -> list[Path]:
    """Plain (non-glob) directories where user-installed CLIs usually live.

    FOLLOW-UP: Windows locations (npm global, %LOCALAPPDATA% shims, .exe/.cmd suffixes)
    are omitted in v1. Linux first; everything root-relative goes through platform.home().
    """
    home = platform.home()
    return [
        home / ".local" / "bin",
        home / ".volta" / "bin",
        home / ".asdf" / "shims",
        Path("/opt/homebrew/bin"),
    ]


def _nvm_bin_dirs(platform: Platform) -> list[Path]:
    """Expand ~/.nvm/versions/node/*/bin. A listing failure means no nvm, not an error."""
    root = platform.home() / ".nvm" / "versions" / "node"
    try:
        names = sorted(platform.list_dir(root))
    except OSError:
        return []
    return [root / n / "bin" for n in names]


def _search_dirs(platform: Platform) -> list[Path]:
    dirs = known_binary_dirs(platform)
    # Keep the documented order: .local/bin, nvm globs, volta, asdf, homebrew.
    return dirs[:1] + _nvm_bin_dirs(platform) + dirs[1:]


def _exists(platform: Platform, path: Path) -> bool:
    try:
        return platform.path_exists(path)
    except OSError:
        return False


def _locate(platform: Platform, name: str, dirs: list[Path]) -> Path | None:
    """Presence only, and nothing is run: PATH first (``platform.which`` walks the absolute PATH entries
    for an executable regular file with exactly this name), then the known install directories.

    Never a login shell (``$SHELL -lc`` would run the user's shell startup files) and never ``--version``
    during a scan: a found CLI is reported as "found, not tested"."""
    if name not in AI_CLIS:
        raise ValueError(f"not an allowed CLI name: {name!r}")
    try:
        on_path = platform.which(name)
    except OSError:
        on_path = None
    if on_path is not None:
        return on_path
    for d in dirs:
        candidate = d / name
        if _exists(platform, candidate):
            return candidate
    return None


def locate_hermes(platform: Platform) -> Path | None:
    """``hermes`` on PATH, presence only: nothing is run and no login shell is started. PATH only, because the
    caller goes on to run what is found, and a stray file in a guessed directory must never be run."""
    try:
        return platform.which("hermes")
    except OSError:
        return None


def detect_ai_clis(platform: Platform) -> list[Finding]:
    dirs = _search_dirs(platform)
    findings: list[Finding] = []
    for name in AI_CLIS:
        try:
            path = _locate(platform, name, dirs)
        except Exception:  # one CLI failing never aborts the rest
            path = None
        if path is None:
            looked = ", ".join(["PATH", *(str(d) for d in dirs)])
            findings.append(Finding(
                id=f"cli:{name}", kind="ai-cli", what=f"{name} CLI (not found)",
                where=f"Looked in: {looked}", state="absent",
                names=(name,), reusable="reference-only",
            ))
            continue
        findings.append(Finding(
            id=f"cli:{name}", kind="ai-cli", what=f"{name} CLI (found, not tested)",
            where=str(path), state="present", names=(name,), reusable="reference-only",
        ))
    return findings
