"""Browserless AWING login: replay the portal's 3 HTTP requests, skipping its UI countdown.

Flow (verified against the live portal): GET portal -> router answers with a meta-refresh to the
cloud login URL (fresh chap_id/chap_challenge) -> POST /Home/VerifyUrl returns the hidden
MikroTik form (username + CHAP-hashed password) -> POST that form to the router /login.
A changed portal returns False (the caller falls back to Edge); network trouble returns None
(the caller retries HTTP later: Edge would be stuck on the same network).
"""

from __future__ import annotations

import html
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from app.security import ALLOWED_CHECK_HOSTS, ALLOWED_PORTAL_HOSTS, validate_url

_UA = "Mozilla/5.0"
# Per-GET timeout. A 2.0 s trial (1.2.1) measured no gain: the router hold dominates.
GET_TIMEOUT = 4.0
# How long to wait for the router's reply to the login POST. It answers after ~9.65 s (98 % of 364
# logged logins within 10.5 s) or never; after a lost POST the next one is accepted in ~0.1 s.
POST_TIMEOUT = 10.5
_REFRESH_RE = re.compile(r"""url=([^"'>]+)""", re.IGNORECASE)
_FORM_ACTION_RE = re.compile(r"""<form[^>]+action=["']([^"']+)["']""", re.IGNORECASE)
_INPUT_RE = re.compile(
    r"""<input[^>]+name=["']([^"']+)["'][^>]+value=["']([^"']*)["']""", re.IGNORECASE
)


class _AllowedRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to whitelisted portal hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl, ALLOWED_PORTAL_HOSTS)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a captive redirect must not visit the login page (new CHAP)."""

    def redirect_request(self, *args, **kwargs):
        return None


def parse_login_form(form_html: str) -> tuple[str, dict[str, str]] | None:
    """Return (action_url, hidden fields) from the portal's authentication form."""
    action = _FORM_ACTION_RE.search(form_html)
    fields = dict(_INPUT_RE.findall(form_html))
    if not action or "username" not in fields or "password" not in fields:
        return None
    return html.unescape(action.group(1)), fields


def fast_login(
    portal_url: str,
    log: Callable[[str], None] = lambda _m: None,
    # two ~5 s router timeouts must still leave room for further tries
    retry_seconds: float = 25.0,
    retry_delay: float = 1.0,
    should_stop: Callable[[], bool] = lambda: False,
    **kwargs,
) -> bool | None:
    """HTTP login, retrying network errors (the router is slow right when the session ends).

    True = logged in. False = the portal itself changed (form, host): a retry cannot help, use Edge.
    None = still a network error after `retry_seconds`, or stopped: try again later, without Edge.
    """
    deadline = time.monotonic() + retry_seconds
    while True:
        result = _fast_login_once(portal_url, log, **kwargs)
        if result is not None:
            return result
        if should_stop() or time.monotonic() + retry_delay >= deadline:
            log("Mạng chưa phản hồi; sẽ thử lại bằng HTTP.")
            return None
        time.sleep(retry_delay)


def _fast_login_once(
    portal_url: str,
    log: Callable[[str], None] = lambda _m: None,
    timeout: float = GET_TIMEOUT,
    verify_timeout: float = 4.0,
    post_timeout: float = POST_TIMEOUT,
    check_url: str = "http://www.msftconnecttest.com/connecttest.txt",
    check_text: str = "Microsoft Connect Test",
) -> bool | None:
    """One HTTP login pass. True once the portal no longer shows its login page.
    None = network error worth retrying; False = give up and use the browser.

    Each visit to the login page makes the router issue a new CHAP challenge and only the
    latest one is valid. So after posting we confirm with the Internet probe (which never
    visits the login page) and retry with a fresh challenge if ours was lost or invalidated.
    """
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _AllowedRedirects(),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )

    probe = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def online() -> bool:
        try:
            req = urllib.request.Request(validate_url(check_url, ALLOWED_CHECK_HOSTS))
            with probe.open(req, timeout=1.0) as resp:
                return check_text in resp.read(4096).decode("utf-8", "replace")
        except Exception:
            return False

    def fetch(
        url: str, data: bytes | None = None, referer: str | None = None, timeout: float = timeout
    ) -> str:
        headers = {"User-Agent": _UA}
        if referer:
            headers["Referer"] = referer
        if data is not None:
            headers["X-Requested-With"] = "XMLHttpRequest"
        req = urllib.request.Request(
            validate_url(url, ALLOWED_PORTAL_HOSTS), data=data, headers=headers
        )
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(1_000_000).decode("utf-8", "replace")

    started = time.monotonic()
    steps: list[str] = []

    def step(name: str) -> None:
        steps.append(f"{name} {time.monotonic() - started:.2f}s")

    def finish(ok: bool, attempt: int) -> bool:
        log(
            f"Đăng nhập nhanh {'OK' if ok else 'không xác nhận'} (lần {attempt}): "
            + ", ".join(steps)
        )
        return ok

    try:
        for attempt in (1, 2, 3):
            refresh = _REFRESH_RE.search(fetch(portal_url))
            if not refresh:
                step("đã đăng nhập")
                return finish(True, attempt)
            step("trang đăng nhập")
            cloud_url = html.unescape(refresh.group(1))
            fetch(cloud_url)  # sets the cloud session cookie
            origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(cloud_url))
            verify = json.loads(fetch(origin + "/Home/VerifyUrl", data=b"", referer=cloud_url))
            parsed = parse_login_form(verify["captiveContext"]["contentAuthenForm"])
            if parsed is None:
                return False
            step("nhận form")
            action, fields = parsed
            confirm_for = verify_timeout
            try:
                fetch(
                    action,
                    data=urllib.parse.urlencode(fields).encode(),
                    referer=cloud_url,
                    timeout=post_timeout,
                )
            except TimeoutError:
                confirm_for = 0.0  # lost POST: Internet will not come up, so probe once and post again
            step("gửi form")
            deadline = time.monotonic() + confirm_for
            while True:
                if online():
                    step("có Internet")
                    return finish(True, attempt)
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        return finish(False, 3)
    except urllib.error.HTTPError as exc:  # an answer, not network trouble (but still an OSError)
        if exc.code >= 500:
            log(f"Đăng nhập nhanh lỗi máy chủ ({exc.code}); thử lại.")
            return None
        log(f"Đăng nhập nhanh không thành công (HTTP {exc.code}); dùng trình duyệt.")
        return False
    except OSError as exc:  # timeout, connection reset, URLError: transient
        log(f"Đăng nhập nhanh lỗi mạng ({type(exc).__name__}); thử lại.")
        return None
    except Exception as exc:  # schema change, disallowed host...
        log(f"Đăng nhập nhanh không thành công ({type(exc).__name__}); dùng trình duyệt.")
        return False


def prewarm(cloud_url: str, timeout: float = 4.0) -> bool:
    """Start the cloud session early (GET + VerifyUrl); the form it returns is not submitted."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _AllowedRedirects(),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    try:
        cloud_url = validate_url(cloud_url, ALLOWED_PORTAL_HOSTS)
        headers = {"User-Agent": _UA, "Referer": cloud_url, "X-Requested-With": "XMLHttpRequest"}
        opener.open(urllib.request.Request(cloud_url, headers=headers), timeout=timeout).read(65536)
        origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(cloud_url))
        req = urllib.request.Request(origin + "/Home/VerifyUrl", data=b"", headers=headers)
        opener.open(req, timeout=timeout).read(65536)
        return True
    except Exception:
        return False
