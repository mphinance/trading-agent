"""Strict URL guard, judged on the parsed URL, never on the text.

``https`` to any host; plain ``http`` only to this computer (``localhost``, ``127.0.0.0/8``, ``::1``).
Always rejected: userinfo (``user:pw@``, or any ``@`` in the authority), a query, a fragment, no host,
a bad port, whitespace, control or non-ASCII characters, a backslash, and anything over the length cap.

The parsed-URL design follows the TraderMatrix Desktop URL guard (Apache-2.0, see THIRD_PARTY.md).
Error text is fixed per reason and never echoes the URL: it may carry a password or a token.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import SplitResult, urlsplit

URL_MAX = 512
LOOPBACK_NAMES = frozenset({"localhost"})

INVALID = "invalid"
SCHEME = "scheme"
HTTP_NOT_LOOPBACK = "http-not-loopback"
USERINFO = "userinfo"
QUERY_OR_FRAGMENT = "query-or-fragment"

_MESSAGES = {
    INVALID: "invalid URL",
    SCHEME: "URL must be https (or http to this computer)",
    HTTP_NOT_LOOPBACK: "plain http is only allowed to this computer (127.0.0.1, ::1, localhost)",
    USERINFO: "URL must not carry credentials",
    QUERY_OR_FRAGMENT: "URL must not carry a query or fragment",
}


class UrlRejected(ValueError):
    """Why a URL was refused. ``reason`` is one of the module constants; the message never holds the URL."""

    def __init__(self, reason: str, *, https_only: bool = False) -> None:
        self.reason = reason
        message = "URL must be https" if reason == SCHEME and https_only else _MESSAGES[reason]
        super().__init__(message)


def is_loopback_host(host: str | None) -> bool:
    """``localhost`` or a loopback IP literal (``127.0.0.0/8``, ``::1``). Other names never qualify."""
    if not host:
        return False
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: object, *, https_only: bool = False, max_len: int = URL_MAX) -> SplitResult:
    """The parsed URL, or UrlRejected. ``https_only`` also refuses loopback http."""
    if not isinstance(url, str) or not url or len(url) > max_len:
        raise UrlRejected(INVALID)
    if "\\" in url or any(c.isspace() or not c.isprintable() or ord(c) > 126 for c in url):
        raise UrlRejected(INVALID)
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port            # raises ValueError on a bad port
    except ValueError:
        raise UrlRejected(INVALID) from None
    if parts.scheme not in ("http", "https") or (https_only and parts.scheme != "https"):
        raise UrlRejected(SCHEME, https_only=https_only)
    if not host or len(host) > 253:
        raise UrlRejected(INVALID)
    if parts.scheme == "http" and not is_loopback_host(host):
        raise UrlRejected(HTTP_NOT_LOOPBACK)
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UrlRejected(USERINFO)
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise UrlRejected(QUERY_OR_FRAGMENT)
    return parts


def url_ok(url: object, *, https_only: bool = False) -> bool:
    try:
        check_url(url, https_only=https_only)
    except UrlRejected:
        return False
    return True
