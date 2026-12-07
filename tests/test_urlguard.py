"""Strict parsed-URL guard: https anywhere, http only to loopback, no userinfo, query or fragment."""
import pytest

from trading_agent import libraries, urlguard
from trading_agent.profile import writer

ACCEPT = [
    "https://api.example.com/v1",
    "https://api.example.com:8443/v1/",
    "https://[2001:db8::1]/v1",
    "http://127.0.0.1:11434/v1",
    "http://127.0.0.2:1234/v1",          # all of 127.0.0.0/8 is loopback
    "http://[::1]:8080/v1",
    "http://localhost:1234/v1",
    "http://LOCALHOST/v1",
]

REJECT = {
    "http to a LAN address": ("http://192.168.1.10/v1", urlguard.HTTP_NOT_LOOPBACK),
    "http to a public name": ("http://api.example.com/v1", urlguard.HTTP_NOT_LOOPBACK),
    "http to a name that only starts like loopback": ("http://127.0.0.1.example.com/v1", urlguard.HTTP_NOT_LOOPBACK),
    "http to localhost lookalike": ("http://localhost.example.com/v1", urlguard.HTTP_NOT_LOOPBACK),
    "userinfo with password": ("https://user:pw@api.example.com/v1", urlguard.USERINFO),
    "userinfo token only": ("https://tok123@api.example.com/v1", urlguard.USERINFO),
    "empty userinfo": ("https://@api.example.com/v1", urlguard.USERINFO),
    "query": ("https://api.example.com/v1?key=abc", urlguard.QUERY_OR_FRAGMENT),
    "empty query": ("https://api.example.com/v1?", urlguard.QUERY_OR_FRAGMENT),
    "fragment": ("https://api.example.com/v1#access_token=abc", urlguard.QUERY_OR_FRAGMENT),
    "empty fragment": ("https://api.example.com/v1#", urlguard.QUERY_OR_FRAGMENT),
    "ftp scheme": ("ftp://api.example.com/v1", urlguard.SCHEME),
    "file scheme": ("file:///etc/passwd", urlguard.SCHEME),
    "no scheme": ("api.example.com/v1", urlguard.SCHEME),
    "no host": ("https:///v1", urlguard.INVALID),
    "bad port": ("https://api.example.com:99999/v1", urlguard.INVALID),
    "space": ("https://api.example.com/v 1", urlguard.INVALID),
    "control char": ("https://api.example.com/\x07", urlguard.INVALID),
    "non-ascii": ("https://exämple.com/v1", urlguard.INVALID),
    "backslash": ("https://api.example.com\\@evil.example/v1", urlguard.INVALID),
    "too long": ("https://api.example.com/" + "a" * 600, urlguard.INVALID),
    "empty": ("", urlguard.INVALID),
    "not a string": (None, urlguard.INVALID),
}


@pytest.mark.parametrize("url", ACCEPT)
def test_accepts(url):
    assert urlguard.check_url(url).hostname
    assert writer._check_http_url(url, what="x") == url


@pytest.mark.parametrize("case", list(REJECT))
def test_rejects_with_reason_and_never_echoes_the_url(case):
    url, reason = REJECT[case]
    with pytest.raises(urlguard.UrlRejected) as e:
        urlguard.check_url(url)
    assert e.value.reason == reason
    if isinstance(url, str) and url:
        assert url not in str(e.value)
        for secret in ("pw", "tok123", "abc"):
            if secret in url:
                assert secret not in str(e.value)
    with pytest.raises(ValueError):
        writer._check_http_url(url, what="x")


@pytest.mark.parametrize("host,ok", [
    ("localhost", True), ("127.0.0.1", True), ("127.255.0.9", True), ("::1", True),
    ("0.0.0.0", False), ("10.0.0.1", False), ("localhost.", False), ("", False), (None, False),
])
def test_is_loopback_host(host, ok):
    assert urlguard.is_loopback_host(host) is ok


def test_https_only_refuses_loopback_http():
    with pytest.raises(urlguard.UrlRejected) as e:
        urlguard.check_url("http://127.0.0.1/v1", https_only=True)
    assert e.value.reason == urlguard.SCHEME and str(e.value) == "URL must be https"
    assert urlguard.url_ok("https://github.com/owner/repo", https_only=True)


@pytest.mark.parametrize("url,ok", [
    ("https://github.com/owner/repo", True),
    ("http://github.com/owner/repo", False),
    ("http://127.0.0.1/repo", False),
    ("https://github.com/owner/repo?tab=readme", False),
    ("https://github.com/owner/repo#readme", False),
    ("https://user:pw@github.com/owner/repo", False),
])
def test_library_source_urls_use_the_guard(url, ok):
    assert libraries._https_url_ok(url) is ok


def test_custom_ai_base_url_uses_the_guard():
    writer.validate_ai_choice(writer.AiChoice("custom", "http://127.0.0.1:8080/v1"))
    for bad in ("http://10.0.0.5:8080/v1", "https://h.example/v1?k=1", "https://u:p@h.example/v1"):
        with pytest.raises(ValueError):
            writer.validate_ai_choice(writer.AiChoice("custom", bad))
