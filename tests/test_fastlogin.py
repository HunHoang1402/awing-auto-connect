import json
import urllib.error
import urllib.request
from email.message import Message

from app import fastlogin

FORM = (
    '<form name="mikrotik" action="http://192.168.200.1/login" method="post">'
    '<input type="hidden" name="username" value="u1"/>'
    '<input type="hidden" name="password" value="abc" />'
    '<input type="hidden" name="dst" value="http://v1.awingconnect.vn/Success" /></form>'
)
CLOUD = "http://v1.awingconnect.vn/login?chap_id=1&amp;x=2"


class _Resp:
    def __init__(self, body):
        self._b = body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self._b


def _fake_opener(calls, form=FORM, ignore_posts=0):
    """Fake portal: logged out until a router POST is accepted (first `ignore_posts` are dropped)."""
    state = {"logged": False, "ignored": 0}

    class Op:
        def open(self, req, timeout=0):
            calls.append((req.full_url, req.data))
            if req.full_url == "http://192.168.200.1/login":
                if state["ignored"] < ignore_posts:
                    state["ignored"] += 1
                else:
                    state["logged"] = True
                return _Resp("ok")
            if req.full_url.startswith("http://www.msftconnecttest.com"):
                if state["logged"]:
                    return _Resp("Microsoft Connect Test")
                raise OSError("captive redirect")
            if req.full_url.startswith("http://awifi.vn"):
                if state["logged"]:
                    return _Resp("<html>status</html>")
                return _Resp(f'<meta http-equiv="refresh" content="0; url={CLOUD}">')
            if req.full_url.endswith("/Home/VerifyUrl"):
                return _Resp(json.dumps({"captiveContext": {"contentAuthenForm": form}}))
            return _Resp("ok")

    return Op()


def test_parse_login_form():
    parsed = fastlogin.parse_login_form(FORM)
    assert parsed is not None
    action, fields = parsed
    assert action == "http://192.168.200.1/login"
    assert fields["username"] == "u1" and fields["password"] == "abc"
    assert fastlogin.parse_login_form("<form></form>") is None


def test_fast_login_posts_form_to_router(monkeypatch):
    calls = []
    op = _fake_opener(calls)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: op)
    logs = []
    assert fastlogin.fast_login("http://awifi.vn/", log=logs.append) is True
    posts = [(u, d) for u, d in calls if u == "http://192.168.200.1/login"]
    assert len(posts) == 1 and b"username=u1" in posts[0][1] and b"password=abc" in posts[0][1]
    assert "&x=2" in calls[1][0]  # html entity in meta refresh was unescaped
    assert "có Internet" in logs[-1]


def test_fast_login_falls_back(monkeypatch):
    calls, logs = [], []
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: _fake_opener(calls, form="<p>none</p>"))
    assert fastlogin.fast_login("http://awifi.vn/", log=logs.append) is False
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: _fake_opener(calls, form=FORM.replace("192.168.200.1", "evil.example")))
    assert fastlogin.fast_login("http://awifi.vn/", log=logs.append) is False
    assert logs and not any("evil.example" in u for u, _ in calls)


def test_fast_login_retries_when_first_challenge_was_invalidated(monkeypatch):
    calls = []
    op = _fake_opener(calls, ignore_posts=1)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: op)
    assert fastlogin.fast_login("http://awifi.vn/", verify_timeout=0.3) is True
    assert sum(u == "http://192.168.200.1/login" for u, _ in calls) == 2


def test_fast_login_false_when_never_logged_in(monkeypatch):
    calls = []
    op = _fake_opener(calls, ignore_posts=9)
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: op)
    assert fastlogin.fast_login("http://awifi.vn/", verify_timeout=0.3) is False


def test_fast_login_router_reply_timeout_still_verified(monkeypatch):
    calls = []
    inner = _fake_opener(calls)

    class Op:
        def open(self, req, timeout=0):
            r = inner.open(req, timeout)
            if req.full_url == "http://192.168.200.1/login":
                raise TimeoutError  # login accepted but the reply never arrives
            return r

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    assert fastlogin.fast_login("http://awifi.vn/", verify_timeout=0.3) is True


def test_fast_login_reposts_at_once_after_a_lost_post(monkeypatch):
    calls, clock, lost = [], {"t": 0.0}, {"n": 1}
    inner = _fake_opener(calls)

    class Op:
        def open(self, req, timeout=0):
            if lost["n"] and req.full_url == "http://192.168.200.1/login":
                lost["n"] -= 1
                clock["t"] += timeout  # the router never answers this one
                raise TimeoutError
            return inner.open(req, timeout)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    monkeypatch.setattr(fastlogin.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(fastlogin.time, "sleep", lambda s: clock.update(t=clock["t"] + s))
    assert fastlogin.fast_login("http://awifi.vn/") is True
    assert clock["t"] <= 11.0  # 15 s hold + 4 s of probing before this fix


def test_fast_login_retries_transient_timeout_before_giving_up(monkeypatch):
    calls, fails = [], {"n": 1}
    inner = _fake_opener(calls)

    class Op:
        def open(self, req, timeout=0):
            if fails["n"] and req.full_url.startswith("http://awifi.vn"):
                fails["n"] -= 1
                raise TimeoutError  # router busy right when the session ends
            return inner.open(req, timeout)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    logs = []
    assert fastlogin.fast_login("http://awifi.vn/", log=logs.append, retry_delay=0.01) is True
    assert any("thử lại" in m for m in logs)


def test_fast_login_default_window_survives_two_slow_timeouts(monkeypatch):
    calls, fails, clock = [], {"n": 2}, {"t": 0.0}
    inner = _fake_opener(calls)

    class Op:
        def open(self, req, timeout=0):
            if fails["n"] and req.full_url.startswith("http://awifi.vn"):
                fails["n"] -= 1
                clock["t"] += 5.0  # router timeout, without really waiting
                raise TimeoutError
            return inner.open(req, timeout)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    monkeypatch.setattr(fastlogin.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(fastlogin.time, "sleep", lambda s: clock.update(t=clock["t"] + s))
    assert fastlogin.fast_login("http://awifi.vn/") is True


def test_fast_login_gives_up_when_retries_run_out_or_stopped(monkeypatch):
    class Op:
        def open(self, req, timeout=0):
            raise TimeoutError

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    assert fastlogin.fast_login("http://awifi.vn/", retry_seconds=0.05, retry_delay=0.01) is None
    assert fastlogin.fast_login("http://awifi.vn/", should_stop=lambda: True) is None


def test_fast_login_structural_error_does_not_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: _fake_opener(calls, form="<p>none</p>"))
    assert fastlogin.fast_login("http://awifi.vn/", retry_delay=0.01) is False
    assert sum(u.startswith("http://awifi.vn") for u, _ in calls) == 1


def test_fast_login_http_error_uses_edge_only_when_the_page_is_gone(monkeypatch):
    code = {"n": 404}

    class Op:
        def open(self, req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, code["n"], "x", Message(), None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Op())
    assert fastlogin.fast_login("http://awifi.vn/", retry_delay=0.01) is False
    code["n"] = 503  # server trouble: keep retrying over HTTP
    assert fastlogin.fast_login("http://awifi.vn/", retry_seconds=0.05, retry_delay=0.01) is None
