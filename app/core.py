"""Core Wi-Fi captive portal auto-connect engine for AWINGAutoConnect."""

from __future__ import annotations

import contextlib
import ctypes
import dataclasses
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:  # selenium (~13 MB) is only imported when the Edge fallback actually runs
    from selenium.webdriver.edge.options import Options

from app.fastlogin import fast_login
from app.security import (
    ALLOWED_CHECK_HOSTS,
    ALLOWED_PORTAL_HOSTS,
    get_app_dir,
    redact_sensitive,
    validate_url,
)

VALID_STATUSES = frozenset({"STOPPED", "WATCHING", "CONNECTED", "RECONNECTING", "ERROR"})

# The active button is <button id="connectToInternet"><span>KẾT NỐI INTERNET (INTERNET ACCESS)</span></button>;
# while counting down it says "... SAU (CONNECTING IN) 3S".
# Locator strategies are selenium's By.ID / By.CSS_SELECTOR / By.XPATH string values.
BUTTON_SELECTORS = (
    ("id", "connectToInternet"),
    ("id", "acceptconnection_BannerOverflow"),
    ("css selector", "button.connect-button"),
    ("xpath", "//button[contains(., 'KẾT NỐI INTERNET')]"),
    ("xpath", "//a[contains(., 'KẾT NỐI INTERNET')]"),
)
READY_BUTTON_PROBE = r"""
const candidates = new Set(document.querySelectorAll(
  '#connectToInternet, #acceptconnection_BannerOverflow, button.connect-button'
));
for (const element of document.querySelectorAll('button, a')) {
  if ((element.innerText || element.textContent || '').toUpperCase().includes('KẾT NỐI INTERNET')) {
    candidates.add(element);
  }
}
for (const element of candidates) {
  const text = (element.innerText || element.textContent || '').toUpperCase();
  const style = window.getComputedStyle(element);
  if (element.disabled || element.getAttribute('aria-disabled') === 'true') continue;
  if (!element.getClientRects().length || style.visibility === 'hidden' || style.display === 'none') continue;
  if (text.includes('SAU') || text.includes('CONNECTING IN')) continue;
  return { supported: true, button: element };
}
return { supported: true, button: null };
"""

# Fixed PowerShell UI Automation script (zero string interpolation) to click
# Edge's native "Continue to site" modal button.
PS_CLICK_CONTINUE = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$winCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ClassNameProperty, 'Chrome_WidgetWin_1'
)
$nameEn = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'Continue to site'
)
$nameVi = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'Tiếp tục truy cập trang web'
)
$btnCond = New-Object System.Windows.Automation.OrCondition($nameEn, $nameVi)
foreach ($win in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $winCond)) {
    $btn = $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
    if ($btn) {
        $pattern = $null
        if ($btn.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
            $pattern.Invoke()
            Write-Output 'CLICKED'
            break
        }
    }
}
"""
_PROXY_ENV_LOCK = threading.Lock()
_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
_NLM_CLSID = UUID("DCB00C01-570F-4A9B-8D69-199FDBA5723B")
_NLM_IID = UUID("DCB00000-570F-4A9B-8D69-199FDBA5723B")
_NLM_INTERNET_FLAGS = 0x40 | 0x400
_NLM_LOCAL_FLAGS = 0x10 | 0x20 | 0x100 | 0x200
_ONLINE_PROBE_INTERVAL = 5.0
_SESSION_END_PROBE_INTERVAL = (
    0.25  # contact the router as soon as the session ends: its ~10 s login delay starts then
)
_ONLINE_STATE_POLL_INTERVAL = 0.5
# The web UI refreshes the portal countdown every 10 seconds. Start fast
# connectivity probes earlier so that a slightly stale countdown still gives
# us a full one-second detection cadence before the gateway expires the session.
_SESSION_END_PROBE_WINDOW = 30
_POST_CLICK_CONFIRM_TIMEOUT = 12.0
_POST_CLICK_PROBE_INTERVAL = 0.25
_PROBE_CONFIRM_DELAY = 0.2
_PROBE_TIMEOUT = 2.0
# Last seconds of a session the expiry is expected, so one failed probe is enough and a lost
# probe is cut short: 1.2.0 measured ~3.4 s from the real drop to "Mất Internet".
_SESSION_END_PROBE_TIMEOUT = 1.0
_WATCH_RESTART_DELAY = 3.0  # first pause before the monitor restarts after an unexpected error
_WAIT_NET_CHECK_INTERVAL = 1.0  # how often the button wait checks if Internet came back
_ONLINE_AGAIN = object()  # returned by the button wait when no click is needed any more
_CAPTIVE_LOGIN_MARKERS = (
    "connecttointernet",
    "acceptconnection_banneroverflow",
    "kết nối internet",
    "internet access",
)


def _windows_connectivity_flags() -> int | None:
    """Read Windows Network List Manager connectivity flags, if available."""
    if os.name != "nt":
        return None

    class _Guid(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    def as_guid(value: UUID) -> _Guid:
        return _Guid.from_buffer_copy(value.bytes_le)

    ole32 = ctypes.OleDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_Guid),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_Guid),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    init_hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    initialized_here = init_hr in (0, 1)  # S_OK or S_FALSE
    if init_hr not in (0, 1, -2147417850):  # also allow RPC_E_CHANGED_MODE
        return None

    manager = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(as_guid(_NLM_CLSID)),
            None,
            0x1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(as_guid(_NLM_IID)),
            ctypes.byref(manager),
        )
        if hr != 0 or not manager.value:
            return None

        vtable = ctypes.cast(manager, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_connectivity = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        )(vtable[13])
        connectivity = ctypes.c_uint32()
        if get_connectivity(manager, ctypes.byref(connectivity)) != 0:
            return None
        return int(connectivity.value)
    except Exception:
        return None
    finally:
        if manager.value:
            vtable = ctypes.cast(manager, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            release = ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(vtable[2])
            release(manager)
        if initialized_here:
            ole32.CoUninitialize()


def _windows_internet_available() -> bool | None:
    """Return Windows Network List Manager's Internet state, or None if unavailable."""
    flags = _windows_connectivity_flags()
    return None if flags is None else bool(flags & _NLM_INTERNET_FLAGS)


def _windows_network_available() -> bool | None:
    """Return whether Windows sees local/subnet connectivity on any interface."""
    flags = _windows_connectivity_flags()
    if flags is None:
        return None
    return bool(flags & (_NLM_INTERNET_FLAGS | _NLM_LOCAL_FLAGS))


@dataclass
class BotConfig:
    """Configuration for the AWING captive portal auto-connect bot."""

    # Trigger AWING's captive redirect. Opening the portal host directly can
    # bypass the AP-supplied session context and land on its Failed state.
    portal_url: str = "http://awifi.vn/"
    check_url: str = "http://www.msftconnecttest.com/connecttest.txt"
    check_text: str = "Microsoft Connect Test"
    wait_before_click: int = 0
    max_wait: int = 60
    wait_after_click: int = 0
    check_every: int = 30
    # HTTP login first (no browser kept open); Edge is only started when it fails.
    # The router holds HTTP logins ~10-16 s, so the gain is memory, not seconds.
    fast_login: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate URLs against security allowlists and check timing bounds."""
        self.portal_url = validate_url(self.portal_url, ALLOWED_PORTAL_HOSTS)
        self.check_url = validate_url(self.check_url, ALLOWED_CHECK_HOSTS)
        if not isinstance(self.check_text, str) or not self.check_text.strip():
            raise ValueError("check_text must be a non-empty string")
        if self.wait_before_click < 0:
            raise ValueError("wait_before_click must be >= 0")
        if self.max_wait < 1:
            raise ValueError("max_wait must be >= 1")
        if self.wait_after_click < 0:
            raise ValueError("wait_after_click must be >= 0")
        if self.check_every < 1:
            raise ValueError("check_every must be >= 1")


def build_edge_options(profile_dir: str | None = None, *, headless: bool = False) -> Options:
    """Build Edge WebDriver options with HTTPS-First disabled and an isolated temp profile."""
    if profile_dir is None:
        profile_dir = tempfile.mkdtemp(prefix="awing_edge_")

    from selenium.webdriver.edge.options import Options

    opts = Options()
    # Disable Edge's HTTPS-First / Automatic HTTPS warning modal on plain HTTP portals.
    opts.add_argument(
        "--disable-features="
        "HttpsUpgrades,"
        "HttpsFirstBalancedMode,"
        "HttpsFirstBalancedModeAutoEnable,"
        "HttpsFirstModeV2ForTypicallySecureUsers,"
        "HttpsFirstDialogUi"
    )
    opts.add_argument("--ignore-certificate-errors")
    opts.add_argument("--no-first-run")
    opts.add_argument("--no-default-browser-check")
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-background-networking")
    opts.add_argument("--dns-prefetch-disable")
    opts.add_argument("--no-proxy-server")
    opts.add_argument("--log-level=3")
    opts.add_argument(f"--user-data-dir={profile_dir}")
    # Captive gateways may take time to redirect from an ordinary HTTP URL.
    # Return immediately and let _wait_for_ready_button poll the resulting DOM.
    opts.page_load_strategy = "none"
    if headless:
        # Optional invisible mode for diagnostics; production reconnects are visible.
        opts.add_argument("--headless=new")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--window-size=1280,720")
    opts.set_capability("acceptInsecureCerts", True)
    opts.add_experimental_option(
        "prefs",
        {
            "https_only_mode_enabled": False,
            "https_first_mode_enabled": False,
            "https_first_balanced_mode_enabled": False,
        },
    )
    # Record temp profile path for cleanup by callers if needed.
    opts._temp_profile_dir = profile_dir  # type: ignore[attr-defined]
    return opts


def click_continue_to_site_dom(
    driver,
    log: Callable[[str], None] | None = None,
) -> bool:
    """Click the DOM version of Edge's insecure-connection prompt, if present."""
    # Fallback 1: DOM interstitial button (if rendered as an HTML error page).
    dom_selectors = (
        "#proceed-button",
        "//button[contains(., 'Continue to site')]",
        "//button[contains(., 'Tiếp tục truy cập trang web')]",
    )
    for sel in dom_selectors:
        by = "css selector" if sel.startswith("#") else "xpath"
        try:
            elements = driver.find_elements(by, sel)
        except Exception:
            continue
        for el in elements:
            try:
                if el.is_displayed() and el.is_enabled():
                    driver.execute_script("arguments[0].click();", el)
                    if log is not None:
                        log("Đã xác nhận trang chào mừng.")
                    return True
            except Exception:
                continue

    return False


def _exception_cause_chain(exc: BaseException, limit: int = 3) -> list[str]:
    """Describe chained root causes so Edge/driver startup failures are diagnosable."""
    causes: list[str] = []
    seen: set[int] = {id(exc)}
    current: BaseException | None = exc.__cause__
    if current is None and not exc.__suppress_context__:
        current = exc.__context__
    while current is not None and len(causes) < limit and id(current) not in seen:
        seen.add(id(current))
        detail = str(current).splitlines()[0].strip()
        causes.append(f"{type(current).__name__}: {detail[:180]}" if detail else type(current).__name__)
        nxt = current.__cause__
        if nxt is None and not current.__suppress_context__:
            nxt = current.__context__
        current = nxt
    return causes


def _run_native_continue_to_site(log: Callable[[str], None] | None = None) -> bool:
    """Synchronously check the native Edge Views modal for compatibility callers."""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", PS_CLICK_CONTINUE],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if "CLICKED" in (result.stdout or ""):
            if log is not None:
                log("Đã xác nhận trang chào mừng.")
            return True
    except Exception:
        pass
    return False


class _NativeContinueCheck:
    """Run the slow native Edge interstitial lookup without blocking portal polling."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        try:
            self.process = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", PS_CLICK_CONTINUE],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            self.process = None

    def poll(self, log: Callable[[str], None] | None = None) -> bool:
        process = self.process
        if process is None or process.poll() is None:
            return False
        self.process = None
        try:
            stdout, _ = process.communicate()
        except Exception:
            stdout = ""
        clicked = "CLICKED" in (stdout or "")
        if clicked and log is not None:
            log("Đã xác nhận trang chào mừng.")
        return clicked

    def close(self) -> None:
        process = self.process
        self.process = None
        if process is None:
            return
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=0.5)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        try:
            process.communicate()
        except Exception:
            pass


def click_continue_to_site(
    driver,
    log: Callable[[str], None] | None = None,
) -> bool:
    """Click the DOM or native Edge insecure-connection prompt synchronously."""
    return click_continue_to_site_dom(driver, log) or _run_native_continue_to_site(log)


def find_ready_button(driver):
    """Find the active captive portal connect button, skipping countdown states."""
    # One WebDriver round trip is substantially cheaper than querying every
    # fallback selector separately during the portal's countdown/loading phase.
    try:
        result = driver.execute_script(READY_BUTTON_PROBE)
        if isinstance(result, dict) and result.get("supported") is True:
            return result.get("button") or False
    except Exception:
        pass

    for by, value in BUTTON_SELECTORS:
        try:
            elements = driver.find_elements(by, value)
        except Exception:
            continue
        for el in elements:
            try:
                if not (el.is_displayed() and el.is_enabled()):
                    continue
                text = (el.text or "").upper()
                if "SAU" in text or "CONNECTING IN" in text:
                    continue
                return el
            except Exception:
                continue
    return False


@contextlib.contextmanager
def _direct_local_proxy_env() -> Iterator[None]:
    """Temporarily clear HTTP(S) proxy env vars and bypass proxy for localhost."""
    with _PROXY_ENV_LOCK:
        saved: dict[str, str | None] = {k: os.environ.get(k) for k in _PROXY_ENV_KEYS}
        saved_no_proxy = os.environ.get("NO_PROXY")
        saved_no_proxy_lower = os.environ.get("no_proxy")
        try:
            for key in _PROXY_ENV_KEYS:
                os.environ.pop(key, None)
            os.environ["NO_PROXY"] = "localhost,127.0.0.1"
            os.environ["no_proxy"] = "localhost,127.0.0.1"
            yield
        finally:
            for key, val in saved.items():
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            if saved_no_proxy is None:
                os.environ.pop("NO_PROXY", None)
            else:
                os.environ["NO_PROXY"] = saved_no_proxy
            if saved_no_proxy_lower is None:
                os.environ.pop("no_proxy", None)
            else:
                os.environ["no_proxy"] = saved_no_proxy_lower


class BotController:
    """Thread-safe controller for monitoring internet access and reconnecting AWING Wi-Fi."""

    def __init__(
        self,
        config: BotConfig | None = None,
        on_status: Callable[[str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        *,
        headless: bool = False,
    ) -> None:
        cfg = dataclasses.replace(config) if config is not None else BotConfig()
        cfg.validate()

        self._config: BotConfig = cfg
        self._on_status = on_status
        self._on_log = on_log
        self._headless = bool(headless)

        self._lock = threading.RLock()
        self._driver_lock = threading.Lock()
        self._reconnect_lock = threading.Lock()
        self._log_lock = threading.Lock()

        self._status: str = "STOPPED"
        self._last_check: str | None = None
        self._last_captive_portal_url: str | None = None
        self._last_captive_probe_host: str | None = None
        self._last_captive_probe_has_login_ui = False
        self._reconnect_count: int = 0
        self._countdown_deadline: float | None = None
        self._countdown_label: str = ""
        self._portal_session_seconds: int | None = None
        self._portal_session_sampled_at: float | None = None
        self._portal_session_known = False

        self._stop_event = threading.Event()
        self._wakeup_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._active_driver = None
        self._active_profile_dir: str | None = None
        self._warm_driver = None
        self._warm_profile_dir: str | None = None
        self._warmup_thread: threading.Thread | None = None
        self._warmup_event = threading.Event()
        self._warmup_event.set()

        self._file_handler: RotatingFileHandler | None = None
        self._logger = self._create_logger()
        # Cached no-proxy opener for fast, repeatable connectivity checks.
        self._probe_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._probe_timeout = _PROBE_TIMEOUT
        self._cached_check_url: str = cfg.check_url
        self._cached_check_text: str = cfg.check_text

    def _create_logger(self) -> logging.Logger:
        log_path: Path = get_app_dir() / "app.log"
        logger = logging.getLogger(f"awing_bot.{id(self)}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler = RotatingFileHandler(
            str(log_path),
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
            delay=True,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        self._file_handler = handler
        return logger

    def _close_log_handler(self) -> None:
        with self._log_lock:
            if self._file_handler is not None:
                handler = self._file_handler
                self._file_handler = None
                try:
                    self._logger.removeHandler(handler)
                except Exception:
                    pass
                try:
                    handler.flush()
                    handler.close()
                except Exception:
                    pass

    @property
    def is_running(self) -> bool:
        with self._lock:
            thread = self._worker_thread
            return thread is not None and thread.is_alive() and not self._stop_event.is_set()

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def last_check(self) -> str | None:
        with self._lock:
            return self._last_check

    @property
    def reconnect_count(self) -> int:
        with self._lock:
            return self._reconnect_count

    @property
    def countdown(self) -> tuple[str, int]:
        with self._lock:
            label = self._countdown_label
            deadline = self._countdown_deadline
        if not label or deadline is None:
            return "", 0
        remaining = max(0, int(deadline - time.monotonic() + 0.999))
        return label, remaining

    @property
    def portal_session_remaining(self) -> int | None:
        with self._lock:
            seconds = self._portal_session_seconds
            sampled_at = self._portal_session_sampled_at
            known = self._portal_session_known
        if not known or seconds is None or sampled_at is None:
            return None
        return max(0, int(seconds - (time.monotonic() - sampled_at)))

    @property
    def portal_session_known(self) -> bool:
        with self._lock:
            return self._portal_session_known

    def update_portal_session(self, remaining_seconds: int | None) -> None:
        with self._lock:
            self._portal_session_known = True
            self._portal_session_seconds = (
                max(0, int(remaining_seconds)) if remaining_seconds is not None else None
            )
            self._portal_session_sampled_at = time.monotonic()

    @property
    def config(self) -> BotConfig:
        with self._lock:
            return dataclasses.replace(self._config)

    def _set_status(self, new_status: str) -> None:
        if new_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {new_status}")
        callback = None
        with self._lock:
            if self._status != new_status:
                self._status = new_status
                callback = self._on_status
        if callback is not None:
            try:
                callback(new_status)
            except Exception:
                pass

    def _log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        redacted = redact_sensitive(f"[{timestamp}] {message}")
        with self._log_lock:
            try:
                self._logger.info(redacted)
            except Exception:
                pass
        callback = self._on_log
        if callback is not None:
            try:
                callback(redacted)
            except Exception:
                pass

    def update_config(self, config: BotConfig) -> None:
        """Validate and atomically update the controller configuration."""
        new_cfg = dataclasses.replace(config)
        new_cfg.validate()
        with self._lock:
            self._config = new_cfg
            self._cached_check_url = new_cfg.check_url
            self._cached_check_text = new_cfg.check_text
        self._wakeup_event.set()
        self._log("Đã cập nhật cài đặt kết nối.")

    def internet_ok(self) -> bool:
        """Probe Microsoft's connectivity check URL directly without proxies."""
        with self._lock:
            check_url = self._cached_check_url
            check_text = self._cached_check_text
        ok = False
        captive_portal_url: str | None = None
        captive_probe_host: str | None = None
        captive_probe_has_login_ui = False
        try:
            req = urllib.request.Request(check_url, method="GET")
            # Keep an offline probe from delaying captive-portal recovery for
            # the full TCP timeout. This probe is only used when Windows says
            # Internet is unavailable or its connectivity state is stale.
            with self._probe_opener.open(req, timeout=self._probe_timeout) as resp:
                body = resp.read().decode("utf-8", errors="ignore").strip()
                ok = body == check_text
                response_url = resp.geturl()
                captive_probe_host = urllib.parse.urlsplit(response_url).hostname
                body_folded = body.casefold()
                captive_probe_has_login_ui = any(
                    marker in body_folded for marker in _CAPTIVE_LOGIN_MARKERS
                )
                if not ok and captive_probe_has_login_ui:
                    # A captive gateway may redirect the probe to an AWING
                    # login page that already carries AP/session context. Keep
                    # its final URL only when the body looks like the login UI
                    # and the host passes the existing portal allowlist.
                    try:
                        captive_portal_url = validate_url(response_url, ALLOWED_PORTAL_HOSTS)
                    except (AttributeError, ValueError):
                        try:
                            # Some gateways transparently replace the probe
                            # response without changing its Microsoft URL.
                            # Reuse that exact URL only when the returned page
                            # itself contains a known AWING login marker.
                            captive_portal_url = validate_url(response_url, ALLOWED_CHECK_HOSTS)
                        except (AttributeError, ValueError):
                            pass
        except Exception:
            ok = False

        with self._lock:
            self._last_check = time.strftime("%H:%M:%S")
            self._last_captive_portal_url = captive_portal_url
            self._last_captive_probe_host = captive_probe_host
            self._last_captive_probe_has_login_ui = captive_probe_has_login_ui
        return ok

    def system_internet_available(self) -> bool | None:
        """Read the OS connectivity state without sending a network request."""
        return _windows_internet_available()

    def system_network_available(self) -> bool | None:
        """Read whether Windows sees local network connectivity on any interface."""
        return _windows_network_available()

    def _set_countdown(self, seconds: float, label: str) -> None:
        with self._lock:
            if seconds <= 0 or not label:
                self._countdown_deadline = None
                self._countdown_label = ""
            else:
                self._countdown_deadline = time.monotonic() + seconds
                self._countdown_label = label

    def start(self) -> None:
        """Start the background monitoring loop (thread-safe, idempotent)."""
        with self._lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return
            self._stop_event.clear()
            self._wakeup_event.clear()
            if self._file_handler is None:  # stop() closes it; re-attach after an off/on toggle
                self._logger = self._create_logger()
            self._worker_thread = threading.Thread(
                target=self._watch_loop,
                name="AWINGBotWorker",
                daemon=True,
            )
            thread = self._worker_thread
        self._set_status("WATCHING")
        self._log("Đã bật tự động kết nối.")
        if not self.config.fast_login:  # HTTP login needs no browser; Edge starts only on fallback
            self._start_browser_warmup()
        thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the monitoring loop immediately and close any WebDriver owned by this controller."""
        self._stop_event.set()
        self._wakeup_event.set()
        self._warmup_event.set()
        self._quit_active_driver()
        self._quit_warm_driver()

        with self._lock:
            thread = self._worker_thread

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

        with self._lock:
            if self._worker_thread is thread and (thread is None or not thread.is_alive()):
                self._worker_thread = None

        self._set_status("STOPPED")
        self._log("Đã tắt tự động kết nối.")
        self._close_log_handler()

    def close(self) -> None:
        """Alias to stop the controller and release log file handles."""
        self.stop()

    def reconnect_now(self) -> str:
        """Trigger an immediate portal reconnect attempt (thread-safe).

        Returns one of: "success", "busy", "failed", "stopped".
        """
        with self._lock:
            was_running = self._worker_thread is not None and self._worker_thread.is_alive()
            if not was_running:
                self._stop_event.clear()
        result = self._reconnect(show_browser=True)
        if not self._stop_event.is_set():
            if result == "success":
                self._set_status("CONNECTED" if self.is_running else "STOPPED")
            elif result == "busy":
                # Keep current status; a reconnect is already in progress.
                pass
            else:
                self._set_status("ERROR")
        return result

    def _quit_active_driver(self) -> None:
        with self._driver_lock:
            driver = self._active_driver
            self._active_driver = None
            profile_dir = self._active_profile_dir
            self._active_profile_dir = None
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
            if profile_dir is not None:
                shutil.rmtree(profile_dir, ignore_errors=True)

    def _quit_warm_driver(self) -> None:
        with self._driver_lock:
            driver = self._warm_driver
            profile_dir = self._warm_profile_dir
            self._warm_driver = None
            self._warm_profile_dir = None
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        if profile_dir is not None:
            shutil.rmtree(profile_dir, ignore_errors=True)

    def _start_browser_warmup(self) -> None:
        """Start an isolated Edge session in the background before it is needed."""
        with self._driver_lock:
            if self._stop_event.is_set() or self._warm_driver is not None:
                return
            if self._warmup_thread is not None and self._warmup_thread.is_alive():
                return
            self._warmup_event.clear()
            thread = threading.Thread(
                target=self._warm_browser,
                name="AWINGBrowserWarmup",
                daemon=True,
            )
            self._warmup_thread = thread
        thread.start()

    def _warm_browser(self) -> None:
        profile_dir = tempfile.mkdtemp(prefix="awing_edge_")
        driver = None
        try:
            opts = build_edge_options(profile_dir=profile_dir, headless=self._headless)
            driver = self._create_driver(opts)
            if not self._headless:
                minimize = getattr(driver, "minimize_window", None)
                if callable(minimize):
                    minimize()
            with self._driver_lock:
                if not self._stop_event.is_set() and self._warm_driver is None:
                    self._warm_driver = driver
                    self._warm_profile_dir = profile_dir
                    driver = None
                    profile_dir = ""
        except Exception as exc:
            self._log(f"Khởi tạo sẵn Edge thất bại: {str(exc).splitlines()[0][:100]}")
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass
            if profile_dir:
                shutil.rmtree(profile_dir, ignore_errors=True)
            self._warmup_event.set()

    def _interruptible_sleep(self, seconds: float, label: str = "") -> bool:
        """Sleep up to `seconds`, returning True immediately if stop was requested."""
        if seconds <= 0:
            return self._stop_event.is_set()
        self._set_countdown(seconds, label)
        try:
            return self._stop_event.wait(timeout=seconds)
        finally:
            self._set_countdown(0, "")

    def _wait_for_ready_button(
        self,
        driver,
        max_wait: float,
        native_continue_check: _NativeContinueCheck | None = None,
    ):
        """Poll for the ready connect button while remaining interruptible on stop."""
        deadline = time.monotonic() + max_wait
        next_net_check = time.monotonic() + _WAIT_NET_CHECK_INTERVAL
        self._set_countdown(max_wait, "Chờ nút kết nối")
        try:
            while not self._stop_event.is_set():
                btn = find_ready_button(driver)
                if btn:
                    if native_continue_check is not None:
                        native_continue_check.close()
                    return btn
                if time.monotonic() >= next_net_check:
                    next_net_check = time.monotonic() + _WAIT_NET_CHECK_INTERVAL
                    # Cheap OS flag first so a slow probe never delays button polling.
                    if self.system_internet_available() is True and self.internet_ok():
                        if native_continue_check is not None:
                            native_continue_check.close()
                        return _ONLINE_AGAIN
                if native_continue_check is not None:
                    native_continue_check.poll(self._log)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self._stop_event.wait(timeout=min(0.2, remaining)):
                    return None
            return None
        finally:
            self._set_countdown(0, "")

    def _confirm_internet_after_reconnect(self, timeout: float) -> bool:
        """Give the captive gateway time to apply login before retrying."""
        started = time.monotonic()
        deadline = started + max(0.0, timeout)
        self._set_countdown(timeout, "Xác nhận Internet sau khi bấm")
        try:
            while not self._stop_event.is_set():
                if self.internet_ok():
                    self._log(f"Internet được xác nhận sau {time.monotonic() - started:.1f} giây.")
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._log(f"Chưa có Internet sau {timeout:.1f} giây xác nhận.")
                    return False
                if self._stop_event.wait(timeout=min(_POST_CLICK_PROBE_INTERVAL, remaining)):
                    return False
            return False
        finally:
            self._set_countdown(0, "")

    def _create_driver(self, opts: Options):
        from selenium import webdriver
        from selenium.webdriver.edge.service import Service as EdgeService

        service = EdgeService()
        service.creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with _direct_local_proxy_env():
            return webdriver.Edge(options=opts, service=service)

    def _reconnect(self, *, show_browser: bool = False) -> str:
        """Use a prewarmed isolated Edge instance to complete captive portal login."""
        if not self._reconnect_lock.acquire(blocking=False):
            self._log("Đang có lần kết nối khác chạy.")
            return "busy"

        profile_dir: str | None = None
        driver = None
        native_continue_check: _NativeContinueCheck | None = None
        attempt_started = time.monotonic()
        keep_driver = False  # only a successful attempt parks its Edge for reuse
        try:
            cfg = self.config
            # config is already validated; avoid re-validating in hot path
            portal_url = cfg.portal_url
            with self._lock:
                captive_portal_url = self._last_captive_portal_url
                captive_probe_host = self._last_captive_probe_host
                captive_probe_has_login_ui = self._last_captive_probe_has_login_ui
            if captive_portal_url:
                try:
                    portal_url = validate_url(captive_portal_url, ALLOWED_PORTAL_HOSTS)
                except ValueError:
                    try:
                        portal_url = validate_url(captive_portal_url, ALLOWED_CHECK_HOSTS)
                    except ValueError:
                        portal_url = cfg.portal_url
                if portal_url != cfg.portal_url:
                    portal_host = urllib.parse.urlsplit(portal_url).hostname
                    self._log(f"Dùng URL phản hồi captive đã xác minh ({portal_host}).")
            elif captive_probe_host:
                self._log(
                    "Không có URL captive AWING được xác minh từ probe "
                    f"(host={captive_probe_host}, login_ui={captive_probe_has_login_ui}); "
                    "dùng URL portal mặc định."
                )
            self._set_status("RECONNECTING")
            self._log("Đang mở cổng đăng nhập AWING.")

            if self._stop_event.is_set():
                return "stopped"

            if cfg.fast_login:
                fast_started = time.monotonic()
                logged_in = fast_login(
                    cfg.portal_url,
                    log=self._log,
                    should_stop=self._stop_event.is_set,
                    check_url=cfg.check_url,
                    check_text=cfg.check_text,
                )
                if logged_in:
                    with self._lock:
                        self._reconnect_count += 1
                    self._log(
                        f"Đã đăng nhập nhanh bằng HTTP sau {time.monotonic() - fast_started:.1f} giây."
                    )
                    return "success"
                if self._stop_event.is_set():
                    return "stopped"
                if logged_in is None:  # network trouble: Edge would only wait on it for a minute
                    return "failed"

            # Let background warmup finish; launching a second browser here
            # would contend with it and waste the work already in progress.
            self._warmup_event.wait()
            if self._stop_event.is_set():
                return "stopped"

            with self._driver_lock:
                driver = self._warm_driver
                profile_dir = self._warm_profile_dir
                self._warm_driver = None
                self._warm_profile_dir = None

            if driver is None:
                profile_dir = tempfile.mkdtemp(prefix="awing_edge_")
                opts = build_edge_options(profile_dir=profile_dir, headless=self._headless)
                driver = self._create_driver(opts)

            from selenium.common.exceptions import TimeoutException

            if not self._headless:
                window_action = getattr(
                    driver,
                    "maximize_window" if show_browser else "minimize_window",
                    None,
                )
                if callable(window_action):
                    window_action()

            self._log(f"Trình duyệt sẵn sàng sau {time.monotonic() - attempt_started:.1f} giây.")

            with self._driver_lock:
                if self._stop_event.is_set():
                    try:
                        driver.quit()
                    except Exception:
                        pass
                    if profile_dir is not None:
                        shutil.rmtree(profile_dir, ignore_errors=True)
                    driver = None
                    profile_dir = None
                    return "stopped"
                self._active_driver = driver
                self._active_profile_dir = profile_dir

            if hasattr(driver, "set_page_load_timeout"):
                driver.set_page_load_timeout(15)
            navigation_timed_out = False
            navigation_started = time.monotonic()
            try:
                # Start the request without waiting for WebDriver's navigation
                # command to follow a slow captive redirect chain. The worker
                # below observes the DOM while Edge continues loading it.
                driver.execute_script("window.location.assign(arguments[0]);", portal_url)
            except Exception:
                # Compatibility fallback for drivers that cannot execute from
                # their initial page or do not support asynchronous navigation.
                try:
                    driver.get(portal_url)
                except TimeoutException:
                    navigation_timed_out = True
                    self._log("Cổng AWING phản hồi chậm; đang kiểm tra trang.")
                    try:
                        driver.execute_script("window.stop();")
                    except Exception:
                        pass
            self._log(
                f"Đã mở yêu cầu cổng đăng nhập sau {time.monotonic() - navigation_started:.1f} giây."
            )

            initial_probe_started = time.monotonic()
            ready_button = find_ready_button(driver)
            self._log(
                f"Kiểm tra nút portal lần đầu mất {time.monotonic() - initial_probe_started:.1f} giây."
            )
            if navigation_timed_out and not ready_button:
                raise TimeoutError("Trang AWING tải chậm, không tìm thấy nút kết nối.")

            if not ready_button:
                # page_load_strategy='none' returns before the portal settles.
                # Give Edge a brief chance to expose its native HTTP interstitial,
                # then wait on the DOM state instead of sleeping a fixed 2s.
                if self._interruptible_sleep(0.25, "Đang mở cổng AWING"):
                    return "stopped"
                interstitial_probe_started = time.monotonic()
                continued = click_continue_to_site_dom(driver, log=self._log)
                self._log(
                    f"Kiểm tra trang chào mừng mất {time.monotonic() - interstitial_probe_started:.1f} giây."
                )
                if continued:
                    ready_button = find_ready_button(driver)
                else:
                    # PowerShell UI Automation can take several seconds to
                    # enumerate Edge windows. Run it alongside the DOM poll.
                    native_check_started = time.monotonic()
                    native_continue_check = _NativeContinueCheck()
                    self._log(
                        f"Đã khởi chạy quét hộp thoại Edge nền sau {time.monotonic() - native_check_started:.1f} giây."
                    )

            if cfg.wait_before_click and self._interruptible_sleep(
                cfg.wait_before_click, "Bấm kết nối sau"
            ):
                return "stopped"

            button_wait_started = time.monotonic()
            btn = ready_button or self._wait_for_ready_button(
                driver, cfg.max_wait, native_continue_check
            )
            if self._stop_event.is_set():
                return "stopped"
            if btn is _ONLINE_AGAIN:
                self._log("Internet đã có lại trong lúc chờ nút; bỏ qua bước bấm.")
                keep_driver = True
                return "success"
            if not btn:
                raise TimeoutError("Không tìm thấy nút kết nối.")
            self._log(
                f"Nút kết nối sẵn sàng sau {time.monotonic() - button_wait_started:.1f} giây."
            )

            driver.execute_script("arguments[0].click();", btn)
            with self._lock:
                self._reconnect_count += 1
            self._log("Đã bấm nút kết nối.")

            keep_driver = True
            return "success"
        except Exception as exc:
            if not self._stop_event.is_set():
                message = str(exc).splitlines()[0].strip() or "Không rõ nguyên nhân."
                self._log(f"Kết nối thất bại: {message[:120]}")
                for cause in _exception_cause_chain(exc):
                    self._log(f"Nguyên nhân gốc: {cause}")
                return "failed"
            return "stopped"
        finally:
            if native_continue_check is not None:
                native_continue_check.close()
            with self._driver_lock:
                active = self._active_driver
                if active is driver:
                    self._active_driver = None
                    self._active_profile_dir = None
            if (
                driver is not None
                and keep_driver
                and not cfg.fast_login  # fast-login mode: close Edge after the fallback
                and not self._stop_event.is_set()
                and self.is_running
            ):
                if not self._headless:
                    minimize = getattr(driver, "minimize_window", None)
                    if callable(minimize):
                        try:
                            minimize()
                        except Exception:
                            pass
                with self._driver_lock:
                    if self._warm_driver is None and not self._stop_event.is_set():
                        self._warm_driver = driver
                        self._warm_profile_dir = profile_dir
                        driver = None
                        profile_dir = None
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass
            if profile_dir is not None:
                shutil.rmtree(profile_dir, ignore_errors=True)
            self._reconnect_lock.release()

    def _wait_for_retry(self, seconds: int, *, wake_on_network: bool = False) -> None:
        deadline = time.monotonic() + max(1, seconds)
        self._set_countdown(seconds, "Thử kết nối lại sau")
        try:
            while not self._stop_event.is_set():
                if wake_on_network and self.system_network_available() is True:
                    return
                if self.system_internet_available() is True:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                self._wakeup_event.clear()
                if self._stop_event.is_set():
                    return
                self._wakeup_event.wait(timeout=min(1.0, remaining))
        finally:
            self._set_countdown(0, "")

    def _connected_probe_interval(self) -> float:
        """Probe more often near a known portal-session expiry."""
        remaining = self.portal_session_remaining
        if remaining is not None and remaining <= _SESSION_END_PROBE_WINDOW:
            return _SESSION_END_PROBE_INTERVAL
        return _ONLINE_PROBE_INTERVAL

    def _watch_loop(self) -> None:
        """Run the monitor; on an unexpected error log it and restart instead of dying silently."""
        delay = _WATCH_RESTART_DELAY
        while not self._stop_event.is_set():
            try:
                self._watch_loop_once()
                return
            except Exception as exc:
                self._set_status("ERROR")
                self._log(
                    f"Lỗi bất ngờ trong vòng theo dõi ({type(exc).__name__}: "
                    f"{str(exc)[:100]}); chạy lại sau {delay:.0f} giây."
                )
                if self._stop_event.wait(timeout=delay):
                    return
                delay = min(delay * 2, 60.0)  # back off so a persistent error cannot spam the log

    def _watch_loop_once(self) -> None:
        internet_confirmed_while_os_stale = False
        internet_suspect = False
        online_probe_failures = 0
        next_online_probe = 0.0
        outage_started: float | None = None
        retry_delay = 1

        def log_recovery() -> None:
            nonlocal outage_started
            if outage_started is not None:
                elapsed = time.monotonic() - outage_started
                self._log(f"Internet đã phục hồi sau {elapsed:.1f} giây.")
                outage_started = None

        while not self._stop_event.is_set():
            os_online = self.system_internet_available()
            probe_result: bool | None = None

            if os_online is False and self.system_network_available() is False:
                # Avoid opening Edge while Wi-Fi/Ethernet has no local link.
                # Resume quickly when Windows reports that the network is back.
                internet_confirmed_while_os_stale = False
                internet_suspect = False
                self._set_status("WATCHING")
                retry_delay = min(5, max(1, retry_delay))
                self._wait_for_retry(retry_delay, wake_on_network=True)
                retry_delay = min(5, retry_delay * 2)
                continue

            if os_online is True:
                internet_confirmed_while_os_stale = False
                retry_delay = 1
                now = time.monotonic()
                remaining = self.portal_session_remaining
                session_ending = remaining is not None and remaining <= _SESSION_END_PROBE_WINDOW
                confirm_needed = 1 if session_ending else 2
                self._probe_timeout = _SESSION_END_PROBE_TIMEOUT if session_ending else _PROBE_TIMEOUT
                if now >= next_online_probe:
                    probe_result = self.internet_ok()
                    interval = self._connected_probe_interval()
                    internet_suspect = not probe_result
                    if probe_result:
                        online_probe_failures = 0
                        next_online_probe = now + interval
                    else:
                        online_probe_failures += 1
                        next_online_probe = now + _PROBE_CONFIRM_DELAY

                if probe_result is False and online_probe_failures < confirm_needed:
                    # One failed external probe can be transient. Confirm it
                    # before disturbing a link Windows still considers online.
                    self._set_status("WATCHING")
                    self._wakeup_event.clear()
                    if not self._stop_event.is_set():
                        until_probe = max(0.05, next_online_probe - time.monotonic())
                        self._wakeup_event.wait(
                            timeout=min(_ONLINE_STATE_POLL_INTERVAL, until_probe)
                        )
                    continue

                if probe_result is True or (probe_result is None and not internet_suspect):
                    if probe_result is True:
                        log_recovery()
                    self._set_countdown(0, "")
                    self._set_status("CONNECTED")
                    self._wakeup_event.clear()
                    if not self._stop_event.is_set():
                        until_probe = max(0.05, next_online_probe - time.monotonic())
                        self._wakeup_event.wait(
                            timeout=min(_ONLINE_STATE_POLL_INTERVAL, until_probe)
                        )
                    continue

                if probe_result is None:
                    self._wakeup_event.clear()
                    if not self._stop_event.is_set():
                        until_probe = max(0.05, next_online_probe - time.monotonic())
                        self._wakeup_event.wait(
                            timeout=min(_ONLINE_STATE_POLL_INTERVAL, until_probe)
                        )
                    continue

                # NLM may stay "online" after a captive portal expires. A
                # failed active probe takes the same reconnect path as NLM offline.
                os_online = False

            if os_online is False and internet_confirmed_while_os_stale:
                # Keep checking while Windows' classifier is stale; a portal
                # timeout does not necessarily cause a Wi-Fi disconnect event.
                now = time.monotonic()
                if now >= next_online_probe:
                    probe_result = self.internet_ok()
                    interval = self._connected_probe_interval()
                    next_online_probe = now + (interval if probe_result else _PROBE_CONFIRM_DELAY)
                    if probe_result:
                        log_recovery()
                    else:
                        internet_confirmed_while_os_stale = False
                        internet_suspect = True
                        # Reuse this failed probe below and reconnect now.
                        os_online = False
                else:
                    self._wakeup_event.clear()
                    if not self._stop_event.is_set():
                        until_probe = max(0.05, next_online_probe - time.monotonic())
                        self._wakeup_event.wait(
                            timeout=min(_ONLINE_STATE_POLL_INTERVAL, until_probe)
                        )
                    continue
                if probe_result:
                    self._set_status("CONNECTED")
                    self._wakeup_event.clear()
                    if not self._stop_event.is_set():
                        until_probe = max(0.05, next_online_probe - time.monotonic())
                        self._wakeup_event.wait(
                            timeout=min(_ONLINE_STATE_POLL_INTERVAL, until_probe)
                        )
                    continue

            # Reuse the active probe above when it already detected a stale
            # Windows "online" status; otherwise probe when NLM reports offline.
            if probe_result is None:
                probe_result = self.internet_ok()
            if probe_result:
                log_recovery()
                internet_suspect = False
                online_probe_failures = 0
                next_online_probe = time.monotonic() + self._connected_probe_interval()
                retry_delay = 1
                if os_online is False:
                    internet_confirmed_while_os_stale = True
                self._set_status("CONNECTED")
                self._wakeup_event.clear()
                if not self._stop_event.is_set():
                    self._wakeup_event.wait(timeout=2.0)
                continue

            if self._stop_event.is_set():
                break

            if outage_started is None:
                outage_started = time.monotonic()
                self._log("Mất Internet. Đang kết nối lại.")
            result = self._reconnect()
            if self._stop_event.is_set():
                break

            if result == "success":
                os_online = self.system_internet_available()
                verified_online = self._confirm_internet_after_reconnect(
                    _POST_CLICK_CONFIRM_TIMEOUT
                )
                if verified_online:
                    log_recovery()
                    internet_suspect = False
                    online_probe_failures = 0
                    next_online_probe = time.monotonic() + self._connected_probe_interval()
                    if os_online is False:
                        internet_confirmed_while_os_stale = True
                    self._set_status("CONNECTED")
                    continue
                internet_suspect = True
                online_probe_failures = 2 if os_online is True else 0
                next_online_probe = time.monotonic() + _PROBE_CONFIRM_DELAY
                self._set_status("WATCHING")
            elif result == "failed":
                self._set_status("ERROR")
            elif result == "busy":
                # Another reconnect is running; wait for the next offline retry window.
                pass
            elif result == "stopped":
                break

            retry_limit = self.config.check_every
            self._wait_for_retry(min(retry_delay, retry_limit))
            retry_delay = min(retry_limit, retry_delay * 2)
