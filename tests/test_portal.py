import io
import urllib.request
from http.client import HTTPMessage

import pytest

from app import portal
from app.security import ALLOWED_PORTAL_HOSTS, AllowedRedirectHandler


def _row(label: str, value: str) -> str:
    return f"<table><tr><td>{label}</td><td>{value}</td></tr></table>"


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("14:59", 899),
        ("1:02:03", 3723),
        ("00:00", 0),
        ("15 phút", 900),
        ("1 giờ 2 phút 3 giây", 3723),
        ("2h 5m", 7500),
        ("45s", 45),
        ("  14   phút  ", 840),
    ],
)
def test_duration_formats(value, seconds):
    assert portal._duration_seconds(value) == seconds


@pytest.mark.parametrize("value", ["", "abc", "unlimited", "::", "1:2:3:4"])
def test_duration_rejects_garbage(value):
    assert portal._duration_seconds(value) is None


@pytest.mark.parametrize(
    "label", ["Thời gian còn lại", "Time left", "Remaining time", "THỜI GIAN CÒN LẠI"]
)
def test_parse_finds_labeled_row(label):
    assert portal.parse_session_remaining_seconds(_row(label, "14:59")) == 899


def test_parse_ignores_unlabeled_and_short_rows():
    html = "<table><tr><td>Tên</td><td>14:59</td></tr><tr><td>còn lại</td></tr></table>"
    assert portal.parse_session_remaining_seconds(html) is None
    assert portal.parse_session_remaining_seconds("") is None
    assert portal.parse_session_remaining_seconds("<p>không có bảng</p>") is None


def test_parse_handles_nested_markup_and_th():
    html = "<table><tr><th><b>Time</b> left</th><td><span>0:30</span></td></tr></table>"
    assert portal.parse_session_remaining_seconds(html) == 30


# --- read_session_remaining_seconds ---------------------------------------


class _Headers:
    def __init__(self, charset=None):
        self._c = charset

    def get_content_charset(self):
        return self._c


class _Resp:
    def __init__(self, body: bytes, charset=None):
        self._b, self.headers = body, _Headers(charset)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self._b[:n]


def _patch_opener(monkeypatch, resp=None, exc=None):
    seen = {}

    class _Opener:
        def open(self, request, timeout=0):
            seen["url"], seen["timeout"] = request.full_url, timeout
            if exc:
                raise exc
            return resp

    monkeypatch.setattr(portal.urllib.request, "build_opener", lambda *h: _Opener())
    return seen


def test_read_returns_seconds_and_clamps_timeout(monkeypatch):
    seen = _patch_opener(monkeypatch, _Resp(_row("Time left", "10:00").encode()))
    assert portal.read_session_remaining_seconds(timeout=0.01) == 600
    assert seen["url"].startswith("http://192.168.200.1") and seen["timeout"] == 0.5


def test_read_uses_meta_charset_when_header_missing(monkeypatch):
    body = ('<meta charset="windows-1258">' + _row("Time left", "1:00")).encode("cp1258")
    _patch_opener(monkeypatch, _Resp(body))
    assert portal.read_session_remaining_seconds() == 60


def test_read_returns_none_on_network_error(monkeypatch):
    _patch_opener(monkeypatch, exc=OSError("down"))
    assert portal.read_session_remaining_seconds() is None


def test_read_rejects_disallowed_host_before_any_request(monkeypatch):
    seen = _patch_opener(monkeypatch, _Resp(b""))
    with pytest.raises(ValueError):
        portal.read_session_remaining_seconds("http://evil.example/")
    assert "url" not in seen


def test_read_installs_allowed_redirect_handler(monkeypatch):
    handlers = []

    def capture(*installed):
        handlers.extend(installed)
        return _Resp(b"")

    monkeypatch.setattr(portal.urllib.request, "build_opener", capture)
    assert portal.read_session_remaining_seconds() is None
    restricted = [h for h in handlers if isinstance(h, AllowedRedirectHandler)]
    assert len(restricted) == 1
    assert restricted[0]._allowed_hosts == ALLOWED_PORTAL_HOSTS


def test_redirect_handler_blocks_ssrf_and_allows_portal_hosts():
    handler = AllowedRedirectHandler(ALLOWED_PORTAL_HOSTS)
    req = urllib.request.Request("http://192.168.200.1/")
    fp = io.BytesIO(b"")
    headers = HTTPMessage()
    with pytest.raises(ValueError):
        handler.redirect_request(
            req, fp, 302, "Found", headers, "http://127.0.0.1:8080/admin"
        )
    redirected = handler.redirect_request(
        req, fp, 302, "Found", headers, "http://v1.awingconnect.vn/login"
    )
    assert redirected is not None and redirected.full_url == "http://v1.awingconnect.vn/login"
