"""Secret storage for the new Hermes profile, and output scrubbing.

Hermes reads the profile ``.env`` with python-dotenv's ``DotEnv(...).parse()``
(``interpolate=False``) and then expands ``${VAR}`` / ``${VAR:-default}`` itself
(hermes_cli/env_loader.py, ``_parse_dotenv_file`` and ``_resolve_dotenv_assignments``).
So this module writes lines that parser reads back byte for byte:

* a value made only of ``_SAFE_BARE`` characters is written bare;
* anything else is double quoted, with ``\\``, ``"``, newline, CR, tab, BEL,
  backspace, form feed and vertical tab written as the escapes dotenv decodes.
  Multi-line values therefore stay on ONE physical line;
* a value containing ``${...}`` is rejected: the loader's interpolation has no
  escape, so it could never round-trip.

KeyringStore is deliberately not implemented in v1: Hermes core does not read
provider keys from the OS keyring, so a secret stored there would silently break
the broker. Keyring support is a documented follow-up behind the same
SecretStore Protocol.

No value is ever logged, printed, stored on an object, or put in an exception.
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import quote, quote_plus, unquote
import secrets as _stdlib_secrets
from bisect import bisect_right
from pathlib import Path
from typing import Iterable, Protocol

from trading_agent.platform import Platform

HIDDEN = "[hidden]"

_NAME_RE = re.compile(r"[A-Z_][A-Z0-9_]*")
_SAFE_BARE = re.compile(r"[A-Za-z0-9_./:@+,%^~-]+")
# Same shape python-dotenv's variables._posix_variable expands (superset: any ${...}).
_INTERPOLATION = re.compile(r"\$\{[^}]*\}")
_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\v": "\\v",
}


class SecretStore(Protocol):
    def set(self, name: str, value: str) -> None: ...
    def exists(self, name: str) -> bool: ...
    def remove(self, name: str) -> None: ...


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ValueError("invalid secret name (expected [A-Z_][A-Z0-9_]*)")


def _check_value(name: str, value: str) -> None:
    """Raises ValueError naming only NAME, never the value."""
    if not isinstance(value, str):
        raise ValueError(f"secret {name} must be a string")
    if "\x00" in value:
        raise ValueError(f"secret {name} contains a NUL byte")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"secret {name} is not valid UTF-8 text") from None
    if _INTERPOLATION.search(value):
        raise ValueError(f"secret {name} contains '${{...}}', which the Hermes .env loader would expand")


def _escape(value: str) -> str:
    return "".join(_ESCAPES.get(c, c) for c in value)


def encode_value(value: str) -> str:
    """Dotenv text for VALUE (bare or double quoted), always one physical line."""
    if value and _SAFE_BARE.fullmatch(value):
        return value
    return f'"{_escape(value)}"'


def _line_name(line: str) -> str | None:
    """Name a line assigns, matching Hermes' ``_env_line_defines_key`` shapes:
    ``NAME=v``, ``export NAME=v``, ``NAME = v``. Comments and blanks give None."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("export "):
        stripped = stripped[7:].lstrip()
    key, sep, _ = stripped.partition("=")
    if not sep:
        return None
    return key.strip()


class EnvFileStore:
    """Dotenv file store. Holds only the path; every operation re-reads the file."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    def __repr__(self) -> str:
        return f"EnvFileStore({str(self._path)!r})"

    __str__ = __repr__

    def _read_lines(self) -> list[str] | None:
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return None
        text = raw.decode("utf-8", errors="surrogateescape")
        lines = text.split("\n")
        # split leaves a trailing "" when the file ends with a newline
        tail = lines.pop()
        out = [line + "\n" for line in lines]
        if tail:
            out.append(tail)
        return out

    def _write_lines(self, lines: list[str]) -> None:
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = directory / f".{self._path.name}.{_stdlib_secrets.token_hex(8)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write("".join(lines).encode("utf-8", errors="surrogateescape"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        _check_value(name, value)
        new_line = f"{name}={encode_value(value)}\n"
        lines = self._read_lines() or []
        out: list[str] = []
        placed = False
        for line in lines:
            if _line_name(line) == name:
                # dotenv: last duplicate wins, so keep exactly one, in the first slot
                if not placed:
                    out.append(new_line)
                    placed = True
                continue
            out.append(line)
        if not placed:
            if out and not out[-1].endswith("\n"):
                out[-1] += "\n"
            out.append(new_line)
        self._write_lines(out)

    def exists(self, name: str) -> bool:
        _check_name(name)
        lines = self._read_lines()
        if lines is None:
            return False
        return any(_line_name(line) == name for line in lines)

    def remove(self, name: str) -> None:
        _check_name(name)
        lines = self._read_lines()
        if lines is None:
            return
        kept = [line for line in lines if _line_name(line) != name]
        if len(kept) != len(lines):
            self._write_lines(kept)


def choose_store(platform: Platform, profile_dir: Path) -> SecretStore:
    """The store for a new profile: its ``.env``.

    A KeyringStore is a documented follow-up behind the same SecretStore Protocol; it is
    not offered in v1 because Hermes core does not read provider keys from the OS
    keyring (injection unverified), so a keyed-in secret would silently break the broker.
    """
    return EnvFileStore(Path(profile_dir) / ".env")


def scrub(text: str, secrets: Iterable[str]) -> str:
    """Replace every secret, and its dotenv, Python-repr, JSON and percent-encoded forms, with ``[hidden]``.

    One pass over TEXT with longest-first alternation: overlapping and substring secrets
    resolve to the longest match, secrets are escaped (never used as patterns), and
    replacement output is never rescanned (a secret like "hid" cannot eat "[hidden]").
    """
    forms: set[str] = set()
    for secret in secrets:
        if not secret:
            continue
        escaped = _escape(secret)
        forms.update((secret, escaped, f'"{escaped}"'))
        # forms a Python or JSON dump of the value would show in a traceback or log line
        forms.add(repr(secret)[1:-1])
        forms.add(json.dumps(secret)[1:-1])
        forms.add(json.dumps(secret, ensure_ascii=False)[1:-1])
        # percent-encoded echoes (URLs, form bodies), upper and lower case hex
        for enc in (quote(secret, safe=""), quote(secret), quote_plus(secret)):
            forms.add(enc)
            forms.add(re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), enc))
        forms.discard("")
    if not forms:
        return text
    pattern = re.compile("|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)))
    return pattern.sub(HIDDEN, text)


def check_secret(name: str, value: str) -> None:
    """Validate a NAME and VALUE pair the way EnvFileStore.set does, without writing.

    Raises ValueError carrying the NAME only, never the value."""
    _check_name(name)
    _check_value(name, value)


# ---- pattern based redaction -------------------------------------------------
# scrub() removes secrets we KNOW. redact_patterns() is the second net for text that
# may carry a secret we do not know (a tool echoing a key the user typed elsewhere).
# Deliberately small and biased toward over-redacting in error reports.
#
# One left-to-right pass over the characters, no regex engine (the single-pass design follows the
# TraderMatrix Desktop redactor, Apache-2.0, see THIRD_PARTY.md). Every rule starts only at a fixed
# kind of position and reads one run of characters forward; a rule that read a run without hiding it
# is blocked until the end of that run, so no run is read twice and hostile input stays linear.
# Rules, in the priority the old multi-pass version applied them:
#   1. URL userinfo         scheme://USERINFO@          -> scheme://[hidden]@
#   2. URL params           ?name=VALUE &... #... ;...  -> name=[hidden] when the (percent-decoded) name
#                           looks sensitive or VALUE is token-like (16+ token chars); a param nested in
#                           another param's value (redirect_uri=https://a/cb?access_token=...) is found too
#   3. auth schemes         Bearer|Basic|Token VALUE    -> scheme [hidden] (a plain word after Basic/Token stays)
#   4. NAME=value lines     NAME=v, NAME: v, "name": "v", --api-key=v, X-Api-Key: v (only the value is hidden)
#   5. sk- keys             sk-XXXXXXXX...
#   6. hex runs             32+ hex chars between non-alphanumerics
#   7. base64 runs          32+ base64 chars (plus up to two "=") with a digit and a letter

_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_ALNUM = _LETTERS | frozenset("0123456789")
_ENV_NAME_CHARS = _ALNUM | {"_"}
_SCHEME_CHARS = _ALNUM | frozenset("+.-")
_PARAM_SEPS = frozenset("?&#;")
_PARAM_NAME_CHARS = _ALNUM | frozenset("_.%-")
_PARAM_STOP = frozenset("&;#\"'")          # plus whitespace; a nested param also stops at "?"
_TOKEN_CHARS = _ALNUM | frozenset("_.~+/-")
_AUTH_VALUE_CHARS = _ALNUM | frozenset("._~+/=-")
_AUTH_SCHEMES = ("bearer", "basic", "token")
_SK_CHARS = _ALNUM | frozenset("_-")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_B64_CHARS = _ALNUM | frozenset("+_-")     # no "/": file paths never form one long run
_B64_EDGE = _B64_CHARS | {"="}
_USERINFO_STOP = frozenset("/@")       # plus whitespace
_SENSITIVE_PARAM = ("token", "key", "secret", "sig", "auth", "passw", "pwd", "credential", "access")
_VALUE_TAIL = "\"'},"
_LOW_MIN_WORDS = ("PASSW", "PWD", "SECRET")
_ENV_WORDS = ("KEY", "TOKEN", "SECRET", "PASSW", "PWD", "AUTH", "CREDENTIAL")
_PROSE_SAFE_WORDS = {"key", "keys", "token", "tokens", "secret", "secrets", "password", "passwd", "pwd", "auth",
                     "credential", "credentials", "apikey"}
_TOKEN_MIN = 16
_AUTH_MIN = 8
_SK_MIN = 7          # characters after the first one following "sk-"
_RUN_MIN = 32
_SCHEME_MAX = 32


def _is_word(c: str) -> bool:
    return c.isalnum() or c == "_"


def _run(s: str, i: int, chars: frozenset) -> int:
    """End of the run of CHARS starting at I."""
    n = len(s)
    while i < n and s[i] in chars:
        i += 1
    return i


def _run_until(s: str, i: int, stop: frozenset) -> int:
    """End of the run of non-whitespace characters not in STOP, starting at I."""
    n = len(s)
    while i < n and s[i] not in stop and not s[i].isspace():
        i += 1
    return i


def _tokenish(value: str) -> bool:
    return len(value) >= _TOKEN_MIN and all(c in _TOKEN_CHARS for c in value)


def _env_name_value(value: str) -> bool:
    """VALUE names another variable (key_env: MY_KEY): A-Z start, upper words joined by single underscores."""
    parts = value.split("_")
    return (len(parts) >= 2 and value[:1] in _LETTERS and value[:1].isupper()
            and all(p and all(c.isdigit() or ("A" <= c <= "Z") for c in p) for p in parts))


def _env_name_sensitive(name: str, prev: str = "") -> bool:
    if name.upper() == name:
        return any(w in name.upper() for w in _ENV_WORDS)
    # mixed or lower case: an identifier with a sensitive segment (api_key, access_token), or the bare word
    segs = name.lower().split("_")
    if name.lower() == "key" and prev == "-":
        return True    # the tail of a header or flag: X-Api-Key, --api-key (a bare "key" or "keyboard" in prose is not)
    return any(seg in _PROSE_SAFE_WORDS for seg in segs) and ("_" in name or name.lower() not in ("key", "keys"))


def _env_value_plain(value: str, min_len: int = 8) -> bool:
    """Not a credential: a ${NAME} reference, an already hidden value, a number, a word like true, or short."""
    return (len(value) < min_len or value.startswith(("${", "[")) or value.isdigit() or "://" in value
            or _env_name_value(value) or value.lower() in ("true", "false", "none", "null"))


def _scheme_before(s: str, colon: int) -> bool:
    """A URL scheme ends at COLON: 1 to 32 scheme characters starting with a letter at a word boundary."""
    k = colon - 1
    while k >= 0 and colon - k <= _SCHEME_MAX and s[k] in _SCHEME_CHARS:
        if s[k] in _LETTERS and (k == 0 or not _is_word(s[k - 1])):
            return True
        k -= 1
    return False


def _param_at(s: str, i: int, outer: bool) -> tuple[int, int, int] | None:
    """URL param starting at separator I: (value start, end of span to hide or -1, end of the outer value).

    OUTER: an outer (non-nested) match may start here, so its value may run through "?". A nested match
    always stops at "?", which is how a param inside another param's value is found."""
    n = len(s)
    name_end = _run(s, i + 1, _PARAM_NAME_CHARS)
    if name_end == i + 1 or name_end >= n or s[name_end] != "=":
        return None
    v0 = name_end + 1
    inner_end = _run_until(s, v0, _PARAM_STOP | {"?"})
    lowered = unquote(s[i + 1:name_end]).lower()
    sensitive = any(k in lowered for k in _SENSITIVE_PARAM)
    outer_end = v0
    if outer:
        outer_end = _run_until(s, inner_end, _PARAM_STOP)
        if outer_end > v0 and (sensitive or _tokenish(s[v0:outer_end])):
            return v0, outer_end, outer_end
    if inner_end > v0 and (sensitive or _tokenish(s[v0:inner_end])):
        return v0, inner_end, outer_end
    return v0, -1, outer_end


def _auth_at(s: str, i: int) -> tuple[int, int, bool] | None:
    """``Bearer|Basic|Token <value>`` at I: (value start, value end, hide?)."""
    n = len(s)
    for scheme in _AUTH_SCHEMES:
        if s[i:i + len(scheme)].lower() == scheme:
            break
    else:
        return None
    ws = k = i + len(scheme)
    while k < n and s[k].isspace():
        k += 1
    if k == ws:
        return None
    end = _run(s, k, _AUTH_VALUE_CHARS)
    if end - k < _AUTH_MIN:
        return None
    value = s[k:end]
    # "basic" and "token" are also English words: a plain lower-case or Title-case word after them is prose
    prose = scheme in ("basic", "token") and value.isalpha() and (value.islower() or value.istitle())
    return k, end, not prose


def _env_at(s: str, i: int) -> tuple[int, int, int] | None:
    """``NAME=value`` / ``NAME: value`` at I: (value start, end of span to hide or -1, value end)."""
    n = len(s)
    name_end = _run(s, i, _ENV_NAME_CHARS)
    k = name_end
    if k < n and s[k] in "\"'":
        k += 1                                   # a quote may close the name (JSON "api_key": "...")
    while k < n and s[k] in " \t":
        k += 1
    if k >= n or s[k] not in "=:":
        return None
    k += 1
    while k < n and s[k] in " \t":
        k += 1
    quote_at = k
    if k < n and s[k] in "\"'":
        k += 1                                   # ...and open the value
    end = _run_until(s, k, frozenset())
    if end == k:
        if k == quote_at:
            return None
        k, end = quote_at, quote_at + 1          # the lone quote is the value
    name = s[i:name_end]
    prev = s[i - 1] if i else ""
    if not _env_name_sensitive(name, prev):
        return k, -1, end
    body = s[k:end].rstrip(_VALUE_TAIL)          # closing quotes and JSON punctuation stay where they were
    low = any(w in name.upper() for w in _LOW_MIN_WORDS)
    if _env_value_plain(body, 4 if low else 8):
        return k, -1, end
    return k, k + len(body), end


def _sk_at(s: str, i: int) -> int:
    """End of an ``sk-`` key at I, or -1."""
    k = i + 3
    if not s.startswith("sk-", i) or k >= len(s) or s[k] not in _ALNUM:
        return -1
    end = _run(s, k + 1, _SK_CHARS)
    return end if end - (k + 1) >= _SK_MIN else -1


def _hex_at(s: str, i: int) -> tuple[int, bool]:
    """(end of a 32+ hex run at I or -1, does a non-alphanumeric follow it?)."""
    end = _run(s, i, _HEX_CHARS)
    if end - i < _RUN_MIN:
        return -1, False
    return end, end >= len(s) or s[end] not in _ALNUM


def _b64_at(s: str, i: int) -> tuple[int, int, bool]:
    """(end of a 32+ base64 run at I or -1, end of it plus up to two "=" when a boundary follows or -1, hide?).
    Hidden only with a digit and a letter, so long plain words and snake_case identifiers stay readable."""
    n = len(s)
    end = _run(s, i, _B64_CHARS)
    if end - i < _RUN_MIN:
        return -1, -1, False
    run = s[i:end]
    secret = any(c.isdigit() for c in run) and any(c in _LETTERS for c in run)
    pad = end
    while pad < n and pad - end < 3 and s[pad] == "=":
        pad += 1
    if pad - end > 2 or (pad < n and s[pad] in _B64_EDGE):
        return end, -1, secret
    return end, pad, secret


def redact_patterns(text: str, *, env_lines: bool = True) -> str:
    """Mask things shaped like credentials: sk-style keys, ``Bearer``/``Basic``/``Token <token>``, hex or
    base64 runs of 32+ chars, URL userinfo, token-looking URL query or fragment values, and the value of
    a ``NAME=value`` or ``NAME: value`` line whose NAME looks like a key, token, secret or password.
    ``env_lines=False`` skips that last rule: the export soft check has stricter config-specific rules of its own.

    One linear pass; see the rule list above. Every rule sees the original text, so one hit never hides
    the start of another; overlapping hits merge into one ``[hidden]``. Idempotent: ``[hidden]`` matches no rule."""
    s = text
    n = len(s)
    spans: list[tuple[int, int]] = []
    # A hex or base64 run whose right edge is not a boundary still counts when another rule's hit starts
    # exactly there: the hidden value is the boundary (the old pass-by-pass version saw "[hidden]" there).
    hex_edge: list[tuple[int, int]] = []
    b64_edge: list[tuple[int, int]] = []
    # Each rule reads a run at most once: after a match (hidden or not) it does not start again inside it.
    hex_spans: list[tuple[int, int]] = []
    pre_env = [0, 0]                     # the last userinfo, param or auth hit

    def pre_env_hit(a: int, b: int) -> None:
        spans.append((a, b))
        pre_env[0], pre_env[1] = a, b

    outer_param_until = auth_until = env_until = sk_until = b64_until = 0
    for i in range(n):
        c = s[i]
        prev = s[i - 1] if i else ""
        if c in _PARAM_SEPS:
            hit = _param_at(s, i, outer=i >= outer_param_until)
            if hit is not None:
                v0, hide_end, outer_end = hit
                outer_param_until = max(outer_param_until, outer_end)
                if hide_end > v0:
                    pre_env_hit(v0, hide_end)
            continue
        if c == ":":
            if s.startswith("://", i) and _scheme_before(s, i):
                at = _run_until(s, i + 3, _USERINFO_STOP)
                if i + 3 < at < n and s[at] == "@":
                    pre_env_hit(i + 3, at)
            continue
        if c in _LETTERS and not (prev and _is_word(prev)):
            if i >= auth_until:
                hit = _auth_at(s, i)
                if hit is not None:
                    v0, end, secret = hit
                    auth_until = end
                    if secret:
                        pre_env_hit(v0, end)
            # inside a userinfo, param or auth hit the old pass-by-pass version saw "[hidden]", not a name
            if env_lines and i >= env_until and not (pre_env[0] <= i < pre_env[1]):
                hit = _env_at(s, i)
                if hit is not None:
                    v0, hide_end, end = hit
                    env_until = end
                    if hide_end > v0:
                        spans.append((v0, hide_end))
            if i >= sk_until:
                end = _sk_at(s, i)
                if end > 0:
                    sk_until = end
                    spans.append((i, end))
        if c in _HEX_CHARS and prev not in _ALNUM:
            end, bounded = _hex_at(s, i)
            if end > 0:
                (hex_spans if bounded else hex_edge).append((i, end))
        if c in _B64_CHARS and prev not in _B64_EDGE and i >= b64_until:
            end, pad, secret = _b64_at(s, i)
            if end > 0:
                b64_until = end
                if secret:
                    if pad > 0:
                        spans.append((i, pad))
                    else:
                        b64_edge.append((i, end))
    starts = {a for a, _ in spans}
    for a, end in hex_edge:
        if end in starts:
            hex_spans.append((a, end))
    spans += hex_spans
    starts.update(a for a, _ in hex_spans)
    # ...and a base64 run may start right where an earlier hit ends (the old version saw "]" there)
    b64_seen = 0
    for e in sorted({b for _, b in spans}):
        if e < b64_seen or e >= n or s[e] not in _B64_CHARS or s[e - 1] not in _B64_EDGE:
            continue
        end, pad, secret = _b64_at(s, e)
        b64_seen = max(e + 1, end)
        if end > 0 and secret:
            if pad > 0:
                spans.append((e, pad))
            else:
                b64_edge.append((e, end))
    cuts = sorted(starts)
    for a, end in b64_edge:
        # the first earlier hit that starts inside the run, or right after it and up to two "="
        j = bisect_right(cuts, a)
        if j < len(cuts) and cuts[j] <= end + 2 and (cuts[j] <= end or s[end:cuts[j]] == "=" * (cuts[j] - end)):
            cut = cuts[j]
            run = s[a:min(cut, end)]
            if (len(run) >= _RUN_MIN and any(c.isdigit() for c in run) and any(c in _LETTERS for c in run)):
                spans.append((a, cut))
    if not spans:
        return text
    spans.sort()
    out: list[str] = []
    emitted = 0
    for start, end in spans:
        if start < emitted:              # overlaps the previous hidden span: extend it
            if end > emitted:
                emitted = end
            continue
        out.append(s[emitted:start])
        out.append(HIDDEN)
        emitted = end
    out.append(s[emitted:])
    return "".join(out)
