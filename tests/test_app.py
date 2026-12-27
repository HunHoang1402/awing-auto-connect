"""Comprehensive automated test suite for AWINGAutoConnect."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from app import __version__
from app.core import (
    BotConfig,
    BotController,
    _NativeContinueCheck,
    build_edge_options,
    click_continue_to_site,
    find_ready_button,
)
from app.security import (
    ALLOWED_CHECK_HOSTS,
    ALLOWED_PORTAL_HOSTS,
    DPAPI_DECRYPT_FAILED,
    PBKDF2_ITERATIONS,
    acquire_single_instance_mutex,
    get_app_dir,
    hash_pin,
    load_config,
    redact_sensitive,
    release_single_instance_mutex,
    save_config,
    validate_url,
    verify_pin,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "dist"
EXE_PATH = DIST_DIR / "AWINGAutoConnect" / "AWINGAutoConnect.exe"
SHA256_PATH = DIST_DIR / "AWINGAutoConnect.exe.sha256"


# ---------------------------------------------------------------------------
# Security tests
# ---------------------------------------------------------------------------


class TestSecurityUrlValidation:
    @pytest.mark.parametrize(
        "url",
        [
            "http://192.168.200.1/",
            "https://192.168.200.1/login?dst=abc",
            "http://v1.awingconnect.vn/portal",
            "https://V1.AWINGCONNECT.VN:443/path",
            "http://awifi.vn/",
            "http://connect.awing.vn/",
        ],
    )
    def test_valid_portal_urls_accepted(self, url: str) -> None:
        assert validate_url(url, ALLOWED_PORTAL_HOSTS) == url

    @pytest.mark.parametrize(
        "url",
        [
            "http://www.msftconnecttest.com/connecttest.txt",
            "https://www.msftconnecttest.com/connecttest.txt",
        ],
    )
    def test_valid_check_urls_accepted(self, url: str) -> None:
        assert validate_url(url, ALLOWED_CHECK_HOSTS) == url

    @pytest.mark.parametrize(
        "bad_url",
        [
            "",
            "   http://192.168.200.1/",
            "http://192.168.200.1/   ",
            "file:///C:/Windows/System32/cmd.exe",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ftp://192.168.200.1/",
            "http://evil.example.com/",
            "http://192.168.200.1.evil.com/",
            "http://user:pass@192.168.200.1/",
            "http://192.168.200.1@evil.com/",
            "http://192.168.200.1\\@evil.com/",
            "http://192.168.200.1/\r\nX-Injected: 1",
            "http://192.168.200.1/\n",
            "http://192.168.200.1/\x00",
            "http://192.168.200.1:99999/",
            "http://127.0.0.1/",
            "http://localhost/",
        ],
    )
    def test_malicious_and_untrusted_urls_rejected(self, bad_url: str) -> None:
        with pytest.raises(ValueError):
            validate_url(bad_url, ALLOWED_PORTAL_HOSTS)

    def test_portal_url_rejected_for_check_hosts(self) -> None:
        with pytest.raises(ValueError):
            validate_url("http://192.168.200.1/", ALLOWED_CHECK_HOSTS)


class TestSecurityPinHashing:
    def test_pbkdf2_iterations_strong(self) -> None:
        assert PBKDF2_ITERATIONS >= 200_000

    def test_hash_and_verify_roundtrip(self) -> None:
        salt_hex, hash_hex = hash_pin("246810")
        assert len(bytes.fromhex(salt_hex)) == 16
        assert len(bytes.fromhex(hash_hex)) == 32
        assert verify_pin("246810", salt_hex, hash_hex) is True
        assert verify_pin("246811", salt_hex, hash_hex) is False
        assert verify_pin("", salt_hex, hash_hex) is False

    def test_random_salts_differ(self) -> None:
        salt1, hash1 = hash_pin("1234")
        salt2, hash2 = hash_pin("1234")
        assert salt1 != salt2
        assert hash1 != hash2

    def test_verify_pin_handles_malformed_inputs(self) -> None:
        assert verify_pin("1234", "not-hex", "abcd") is False
        assert verify_pin("1234", "", "abcd") is False
        assert verify_pin("1234", "00112233", "") is False


class TestSecurityLogRedaction:
    def test_redacts_mac_addresses(self) -> None:
        raw = (
            "Device aa:bb:cc:dd:ee:ff and AA-BB-CC-DD-EE-FF "
            "url=http://192.168.200.1/?mac=11%3A22%3A33%3A44%3A55%3A66"
        )
        redacted = redact_sensitive(raw)
        assert "aa:bb:cc:dd:ee:ff" not in redacted
        assert "AA-BB-CC-DD-EE-FF" not in redacted
        assert "11%3A22%3A33%3A44%3A55%3A66" not in redacted
        assert redacted.count("[REDACTED_MAC]") == 3

    def test_redacts_portal_secrets_query_and_json(self) -> None:
        raw = (
            "GET http://192.168.200.1/login?chap_id=0x1a&chap_challenge=deadbeef1234"
            "&sessionId=sess_998877&access_token=tok_secret_xyz "
            '{"sessionId": "json_sess_1", "token": "json_tok_2", "chap_id": "cid_3"}'
        )
        redacted = redact_sensitive(raw)
        for secret in (
            "0x1a",
            "deadbeef1234",
            "sess_998877",
            "tok_secret_xyz",
            "json_sess_1",
            "json_tok_2",
            "cid_3",
        ):
            assert secret not in redacted
        assert "[REDACTED]" in redacted


class TestSecurityConfigAndMutex:
    def test_config_roundtrip_and_dpapi_protection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        app_dir = get_app_dir()
        assert app_dir == tmp_path / "AWINGAutoConnect"
        assert app_dir.is_dir()

        salt_hex, hash_hex = hash_pin("9876")
        cfg = {
            "check_every": 45,
            "wait_before_click": 8,
            "locked": True,
            "pin_salt": salt_hex,
            "pin_hash": hash_hex,
        }
        save_config(cfg)

        config_file = app_dir / "config.json"
        assert config_file.is_file()
        raw_disk = config_file.read_text(encoding="utf-8")
        assert salt_hex not in raw_disk
        assert hash_hex not in raw_disk
        raw_json = json.loads(raw_disk)
        assert "__dpapi__" in raw_json["pin_hash"]
        assert "__dpapi__" in raw_json["pin_salt"]

        loaded = load_config()
        assert loaded["check_every"] == 45
        assert loaded["wait_before_click"] == 8
        assert loaded["locked"] is True
        assert loaded["pin_salt"] == salt_hex
        assert loaded["pin_hash"] == hash_hex
        assert verify_pin("9876", loaded["pin_salt"], loaded["pin_hash"]) is True

    def test_corrupted_dpapi_pin_config_fails_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        app_dir = get_app_dir()
        (app_dir / "config.json").write_text(
            json.dumps(
                {
                    "locked": True,
                    "pin_salt": {"__dpapi__": "bm90LWRlY3J5cHRhYmxl"},
                    "pin_hash": {"__dpapi__": "bm90LWRlY3J5cHRhYmxl"},
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("app.security.dpapi_unprotect", side_effect=OSError("DPAPI failed")):
            loaded = load_config()
        assert loaded["pin_salt"] == DPAPI_DECRYPT_FAILED
        assert loaded["pin_hash"] == DPAPI_DECRYPT_FAILED
        assert verify_pin("1234", str(loaded["pin_salt"]), str(loaded["pin_hash"])) is False

    def test_set_autostart_rejects_control_chars_in_frozen_path_and_args(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import security

        fake_winreg = mock.MagicMock()
        monkeypatch.setattr(security, "winreg", fake_winreg)
        monkeypatch.setattr(security.sys, "frozen", True, raising=False)
        monkeypatch.setattr(security.sys, "executable", "C:\\Program Files\\App\ncalc.exe")
        with pytest.raises(ValueError):
            security.set_autostart(True)
        exe = "C:\\Program Files\\App\\AWINGAutoConnect.exe"
        monkeypatch.setattr(security.sys, "executable", exe)
        with pytest.raises(ValueError):
            security.set_autostart(True, extra_args="--minimized\r\ncalc")
        security.set_autostart(True, extra_args="--minimized")
        fake_winreg.SetValueEx.assert_called_once()
        assert fake_winreg.SetValueEx.call_args[0][4] == f'"{exe}" --minimized'

    def test_single_instance_mutex(self) -> None:
        mutex_name = f"Local\\AWINGAutoConnectTestMutex_{os.getpid()}_{time.time_ns()}"
        handle1 = acquire_single_instance_mutex(mutex_name)
        assert handle1 is not None
        try:
            handle2 = acquire_single_instance_mutex(mutex_name)
            assert handle2 is None
        finally:
            release_single_instance_mutex(handle1)

        # After release, acquiring again succeeds.
        handle3 = acquire_single_instance_mutex(mutex_name)
        assert handle3 is not None
        release_single_instance_mutex(handle3)


# ---------------------------------------------------------------------------
# Core engine tests
# ---------------------------------------------------------------------------


class _FakeElement:
    def __init__(self, text: str, displayed: bool = True, enabled: bool = True) -> None:
        self.text = text
        self._displayed = displayed
        self._enabled = enabled

    def is_displayed(self) -> bool:
        return self._displayed

    def is_enabled(self) -> bool:
        return self._enabled


class _FakeDriver:
    def __init__(
        self, elements_by_locator: dict[tuple[str, str], list[_FakeElement]] | None = None
    ) -> None:
        self.elements_by_locator = elements_by_locator or {}
        self.visited_urls: list[str] = []
        self.clicked_elements: list[_FakeElement] = []
        self.quit_called: bool = False
        self.minimize_count = 0
        self.maximize_count = 0

    def get(self, url: str) -> None:
        self.visited_urls.append(url)

    def find_elements(self, by: str, value: str) -> list[_FakeElement]:
        return list(self.elements_by_locator.get((by, value), []))

    def execute_script(self, script: str, *args) -> None:
        if "window.location.assign" in script and args:
            self.visited_urls.append(args[0])
        elif "arguments[0].click()" in script and args:
            self.clicked_elements.append(args[0])

    def minimize_window(self) -> None:
        self.minimize_count += 1

    def maximize_window(self) -> None:
        self.maximize_count += 1

    def quit(self) -> None:
        self.quit_called = True


@pytest.fixture(autouse=True)
def _no_real_fast_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these Edge-flow tests off the real network; the HTTP path has its own tests."""
    monkeypatch.setattr("app.core.fast_login", lambda *a, **k: False)


class TestCoreEngine:
    def test_package_version(self) -> None:
        assert isinstance(__version__, str) and bool(__version__)

    def test_bot_config_rejects_invalid_urls_and_bounds(self) -> None:
        defaults = BotConfig()
        assert defaults.wait_before_click == 0
        assert defaults.wait_after_click == 0
        with pytest.raises(ValueError):
            BotConfig(portal_url="http://evil.com/")
        with pytest.raises(ValueError):
            BotConfig(portal_url="javascript:alert(1)")
        with pytest.raises(ValueError):
            BotConfig(check_url="http://evil.com/check")
        with pytest.raises(ValueError):
            BotConfig(check_every=0)
        with pytest.raises(ValueError):
            BotConfig(wait_before_click=-1)

    def test_windows_network_state_distinguishes_local_link_from_internet(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ctrl = BotController()
        monkeypatch.setattr("app.core._windows_connectivity_flags", lambda: 0x20)
        assert ctrl.system_network_available() is True
        assert ctrl.system_internet_available() is False
        monkeypatch.setattr("app.core._windows_connectivity_flags", lambda: 0)
        assert ctrl.system_network_available() is False
        monkeypatch.setattr("app.core._windows_connectivity_flags", lambda: None)
        assert ctrl.system_network_available() is None
        ctrl.close()

    def test_internet_probe_keeps_only_allowlisted_captive_redirects(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

        class _Response:
            def __init__(self, body: str, url: str) -> None:
                self.body = body
                self.url = url

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return self.body.encode()

            def geturl(self):
                return self.url

        class _Opener:
            def __init__(self, response):
                self.response = response

            def open(self, *_args, **_kwargs):
                return self.response

        ctrl = BotController()
        try:
            ctrl._last_captive_portal_url = "http://connect.awing.vn/old"
            ctrl._probe_opener = _Opener(  # pyright: ignore[reportAttributeAccessIssue]
                _Response(
                    "Microsoft Connect Test", "http://www.msftconnecttest.com/connecttest.txt"
                )
            )
            assert ctrl.internet_ok() is True
            assert ctrl._last_captive_portal_url is None

            redirected_url = "http://connect.awing.vn/session?context=sample"
            ctrl._probe_opener = _Opener(  # pyright: ignore[reportAttributeAccessIssue]
                _Response('<button id="connectToInternet">Connect</button>', redirected_url)
            )
            assert ctrl.internet_ok() is False
            assert ctrl._last_captive_portal_url == redirected_url

            check_url = "http://www.msftconnecttest.com/connecttest.txt"
            ctrl._probe_opener = _Opener(  # pyright: ignore[reportAttributeAccessIssue]
                _Response('<button id="connectToInternet">Connect</button>', check_url)
            )
            assert ctrl.internet_ok() is False
            assert ctrl._last_captive_portal_url == check_url

            ctrl._probe_opener = _Opener(  # pyright: ignore[reportAttributeAccessIssue]
                _Response(
                    '<button id="connectToInternet">Connect</button>', "http://evil.example/login"
                )
            )
            assert ctrl.internet_ok() is False
            assert ctrl._last_captive_portal_url is None
        finally:
            ctrl.close()

    def test_reconnect_reuses_validated_captive_redirect_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("Connect to Internet")
        fake_driver = _FakeDriver({(By.ID, "connectToInternet"): [ready_btn]})
        ctrl = BotController()
        redirected_url = "http://connect.awing.vn/session?context=sample"
        ctrl._last_captive_portal_url = redirected_url
        try:
            with mock.patch.object(ctrl, "_create_driver", return_value=fake_driver):
                assert ctrl.reconnect_now() == "success"
            assert fake_driver.visited_urls == [redirected_url]
        finally:
            ctrl.close()

    def test_build_edge_options_isolated_profile_and_https_flags(self, tmp_path: Path) -> None:
        profile_dir = str(tmp_path / "edge_profile")
        opts = build_edge_options(profile_dir=profile_dir)
        args = opts.arguments
        assert "--headless=new" not in args
        assert opts.page_load_strategy == "none"
        assert any("--disable-features=" in a and "HttpsFirstDialogUi" in a for a in args)
        assert f"--user-data-dir={profile_dir}" in args
        assert "--ignore-certificate-errors" in args
        prefs = opts.experimental_options.get("prefs", {})
        assert prefs.get("https_only_mode_enabled") is False
        assert prefs.get("https_first_mode_enabled") is False
        assert prefs.get("https_first_balanced_mode_enabled") is False

    def test_find_ready_button_skips_countdown(self) -> None:
        from selenium.webdriver.common.by import By

        countdown_btn = _FakeElement("KẾT NỐI INTERNET SAU (CONNECTING IN) 3S")
        ready_btn = _FakeElement("KẾT NỐI INTERNET (INTERNET ACCESS)")

        driver_countdown = _FakeDriver({(By.ID, "connectToInternet"): [countdown_btn]})
        assert find_ready_button(driver_countdown) is False

        driver_ready = _FakeDriver({(By.ID, "connectToInternet"): [countdown_btn, ready_btn]})
        assert find_ready_button(driver_ready) is ready_btn

    def test_find_ready_button_uses_single_script_probe_when_supported(self) -> None:
        ready_btn = _FakeElement("KẾT NỐI INTERNET (INTERNET ACCESS)")
        driver = _FakeDriver()
        with mock.patch.object(
            driver,
            "execute_script",
            return_value={"supported": True, "button": ready_btn},
        ) as execute_script:
            assert find_ready_button(driver) is ready_btn
        execute_script.assert_called_once()

    def test_find_current_awing_campaign_button(self) -> None:
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("Connect to Internet")
        driver = _FakeDriver({(By.ID, "acceptconnection_BannerOverflow"): [ready_btn]})
        assert find_ready_button(driver) is ready_btn

    def test_click_continue_to_site_dom_fallback(self) -> None:
        from selenium.webdriver.common.by import By

        proceed_btn = _FakeElement("Continue to site")
        driver = _FakeDriver({(By.CSS_SELECTOR, "#proceed-button"): [proceed_btn]})
        logs: list[str] = []
        with mock.patch("app.core.subprocess.run") as mock_run:
            assert click_continue_to_site(driver, log=logs.append) is True
            mock_run.assert_not_called()
        assert driver.clicked_elements == [proceed_btn]
        assert any("xác nhận trang chào mừng" in msg for msg in logs)

    def test_native_continue_check_polls_and_logs_without_blocking(self, monkeypatch) -> None:
        class _CompletedProcess:
            returncode: int | None = None

            def poll(self):
                return self.returncode

            def communicate(self):
                return "CLICKED", ""

        process = _CompletedProcess()
        monkeypatch.setattr("app.core.subprocess.Popen", lambda *args, **kwargs: process)
        check = _NativeContinueCheck()
        logs: list[str] = []

        assert check.process is process
        assert check.poll(logs.append) is False
        process.returncode = 0
        assert check.poll(logs.append) is True
        assert check.process is None
        assert logs == ["Đã xác nhận trang chào mừng."]

    def test_native_continue_check_close_terminates_pending_process(self, monkeypatch) -> None:
        class _RunningProcess:
            returncode: int | None = None
            terminated = False

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = -1

            def wait(self, timeout=None):
                return self.returncode

            def communicate(self):
                return "", ""

        process = _RunningProcess()
        monkeypatch.setattr("app.core.subprocess.Popen", lambda *args, **kwargs: process)
        check = _NativeContinueCheck()
        check.close()

        assert process.terminated is True
        assert check.process is None

    def test_controller_start_stop_and_interruptible_sleep(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        statuses: list[str] = []
        logs: list[str] = []
        cfg = BotConfig(
            check_every=60, wait_before_click=0, wait_after_click=0, max_wait=5, fast_login=False
        )  # legacy mode: Edge is pre-warmed, so stop() must close it
        ctrl = BotController(config=cfg, on_status=statuses.append, on_log=logs.append)

        fake_driver = _FakeDriver()
        with (
            mock.patch.object(ctrl, "internet_ok", return_value=True),
            mock.patch.object(ctrl, "system_network_available", return_value=True),
            mock.patch.object(ctrl, "_create_driver", return_value=fake_driver),
        ):
            assert ctrl.status == "STOPPED"
            assert ctrl.is_running is False

            ctrl.start()
            deadline = time.monotonic() + 3.0
            while ctrl.status != "CONNECTED" and time.monotonic() < deadline:
                time.sleep(0.05)

            assert ctrl.is_running is True
            assert ctrl.status == "CONNECTED"
            assert "WATCHING" in statuses
            assert "CONNECTED" in statuses

            # Stop should interrupt the 60s wait immediately.
            t0 = time.monotonic()
            ctrl.stop(timeout=3.0)
            elapsed = time.monotonic() - t0
            assert elapsed < 2.0
            assert ctrl.is_running is False
            assert ctrl.status == "STOPPED"
            assert fake_driver.quit_called is True

        log_file = tmp_path / "AWINGAutoConnect" / "app.log"
        assert log_file.is_file()
        assert len(logs) >= 2

    def test_controller_interruptible_sleep_wakes_on_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController()

        def trigger_stop() -> None:
            time.sleep(0.15)
            ctrl.stop()

        stopper = threading.Thread(target=trigger_stop, daemon=True)
        stopper.start()
        t0 = time.monotonic()
        interrupted = ctrl._interruptible_sleep(10.0)
        elapsed = time.monotonic() - t0
        stopper.join(timeout=2.0)

        assert interrupted is True
        assert elapsed < 2.0

    def test_controller_reconnect_now_mocked_webdriver(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("KẾT NỐI INTERNET (INTERNET ACCESS)")
        fake_driver = _FakeDriver({(By.ID, "connectToInternet"): [ready_btn]})
        logs: list[str] = []

        cfg = BotConfig(wait_before_click=0, wait_after_click=0, max_wait=5, check_every=30)
        ctrl = BotController(config=cfg, on_log=logs.append)

        with (
            mock.patch.object(ctrl, "_create_driver", return_value=fake_driver),
            mock.patch.object(ctrl, "_interruptible_sleep", return_value=False) as sleep_mock,
            mock.patch("app.core._NativeContinueCheck", return_value=None),
        ):
            result = ctrl.reconnect_now()
        assert result == "success"
        assert fake_driver.visited_urls == ["http://awifi.vn/"]
        assert fake_driver.clicked_elements == [ready_btn]
        assert fake_driver.quit_called is True
        assert fake_driver.maximize_count == 1
        assert ctrl.reconnect_count == 1
        sleep_mock.assert_not_called()
        assert ctrl.status == "STOPPED"
        ctrl.close()

    def test_reconnect_confirmation_waits_for_delayed_internet(self) -> None:
        ctrl = BotController()
        with (
            mock.patch.object(ctrl, "internet_ok", side_effect=[False, False, True]) as probe,
            mock.patch.object(ctrl._stop_event, "wait", return_value=False) as stop_wait,
        ):
            assert ctrl._confirm_internet_after_reconnect(timeout=2.0) is True
        assert probe.call_count == 3
        assert stop_wait.call_count == 2
        assert [call.kwargs["timeout"] for call in stop_wait.call_args_list] == [
            0.25,
            0.25,
        ]
        ctrl.close()

    def test_background_reconnect_keeps_edge_minimized(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("Connect to Internet")
        fake_driver = _FakeDriver({(By.ID, "connectToInternet"): [ready_btn]})
        config = BotConfig(wait_before_click=0, wait_after_click=0, max_wait=1)
        ctrl = BotController(config=config)
        with (
            mock.patch.object(ctrl, "_create_driver", return_value=fake_driver),
            mock.patch.object(ctrl, "_interruptible_sleep", return_value=False),
            mock.patch("app.core._NativeContinueCheck", return_value=None),
        ):
            assert ctrl._reconnect() == "success"
        assert fake_driver.maximize_count == 0
        assert fake_driver.minimize_count == 1
        assert fake_driver.clicked_elements == [ready_btn]
        assert fake_driver.quit_called is True
        ctrl.close()

    def test_reconnect_uses_fast_login_without_opening_edge(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("app.core.fast_login", lambda *a, **k: True)
        ctrl = BotController(config=BotConfig(fast_login=True))
        with mock.patch.object(ctrl, "_create_driver") as create:
            assert ctrl._reconnect() == "success"
            create.assert_not_called()
        ctrl.close()

    def test_network_error_retries_later_without_opening_edge(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("app.core.fast_login", lambda *a, **k: None)
        ctrl = BotController(config=BotConfig(fast_login=True))
        with mock.patch.object(ctrl, "_create_driver") as create:
            assert ctrl._reconnect() == "failed"
            create.assert_not_called()
        ctrl.close()

    def test_fast_login_mode_does_not_prewarm_edge(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController(config=BotConfig(fast_login=True))
        with (
            mock.patch.object(ctrl, "_start_browser_warmup") as warm,
            mock.patch.object(ctrl, "_watch_loop"),
        ):
            ctrl.start()
        warm.assert_not_called()
        ctrl.close()
        legacy = BotController(config=BotConfig(fast_login=False))
        with (
            mock.patch.object(legacy, "_start_browser_warmup") as warm,
            mock.patch.object(legacy, "_watch_loop"),
        ):
            legacy.start()
        warm.assert_called_once()
        legacy.close()

    def test_edge_fallback_closes_browser_in_fast_login_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        btn = _FakeElement("Connect to Internet")
        driver = _FakeDriver({(By.ID, "connectToInternet"): [btn]})
        ctrl = BotController(
            config=BotConfig(fast_login=True, max_wait=1)
        )  # fast_login() patched to False
        with (
            mock.patch.object(ctrl, "_create_driver", return_value=driver),
            mock.patch.object(ctrl, "_interruptible_sleep", return_value=False),
            mock.patch("app.core._NativeContinueCheck", return_value=None),
            mock.patch.object(
                type(ctrl), "is_running", new_callable=mock.PropertyMock, return_value=True
            ),
        ):
            assert ctrl._reconnect() == "success"
        assert driver.clicked_elements == [btn]
        assert driver.quit_called is True
        assert ctrl._warm_driver is None
        ctrl.close()

    def test_failed_attempt_discards_dead_browser_instead_of_reusing_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A closed Edge window (invalid session id) must not be parked for the next attempt."""

        class _DeadDriver(_FakeDriver):
            def execute_script(self, script: str, *args):
                raise RuntimeError("invalid session id")

            def get(self, url: str) -> None:
                raise RuntimeError("invalid session id")

        dead = _DeadDriver()
        ctrl = BotController()
        ctrl._warm_driver = dead  # pyright: ignore[reportAttributeAccessIssue]
        with mock.patch.object(
            type(ctrl), "is_running", new_callable=mock.PropertyMock, return_value=True
        ):
            assert ctrl._reconnect() == "failed"
        assert ctrl._warm_driver is None
        assert dead.quit_called is True
        ctrl.close()

    def test_file_log_survives_stop_then_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Toggling the bot off and on again must not silence app.log."""
        from app.security import get_app_dir

        ctrl = BotController()
        monkeypatch.setattr(ctrl, "_watch_loop", lambda: None)
        monkeypatch.setattr(ctrl, "_start_browser_warmup", lambda: None)
        ctrl.stop()
        ctrl.start()
        ctrl._log("sau-khi-bat-lai")
        ctrl._close_log_handler()
        assert "sau-khi-bat-lai" in (get_app_dir() / "app.log").read_text(encoding="utf-8")

    def test_watch_loop_logs_and_restarts_after_unexpected_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("app.core._WATCH_RESTART_DELAY", 0.01)
        logs: list[str] = []
        ctrl = BotController(on_log=logs.append)
        calls: list[int] = []

        def flaky() -> None:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            ctrl._stop_event.set()

        monkeypatch.setattr(ctrl, "_watch_loop_once", flaky)
        ctrl._watch_loop()
        assert len(calls) == 2
        assert any(
            "Lỗi bất ngờ trong vòng theo dõi" in line and "RuntimeError" in line for line in logs
        )
        ctrl.close()

    def test_reconnect_stops_waiting_for_button_when_internet_returns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Internet came back on its own: do not stay in RECONNECTING until max_wait."""
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        fake_driver = _FakeDriver()  # the connect button never appears
        ctrl = BotController(config=BotConfig(wait_before_click=0, max_wait=30))
        monkeypatch.setattr("app.core._WAIT_NET_CHECK_INTERVAL", 0.05)
        with (
            mock.patch.object(ctrl, "_create_driver", return_value=fake_driver),
            mock.patch.object(ctrl, "system_internet_available", return_value=True),
            mock.patch.object(ctrl, "internet_ok", return_value=True),
            mock.patch("app.core._NativeContinueCheck", return_value=None),
        ):
            started = time.monotonic()
            assert ctrl._reconnect() == "success"
        assert time.monotonic() - started < 10
        assert fake_driver.clicked_elements == []
        ctrl.close()

    def test_watch_loop_confirms_first_login_before_retrying(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController()
        attempts: list[bool] = []
        confirmations: list[float] = []
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: False)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        monkeypatch.setattr(ctrl, "internet_ok", lambda: False)

        def reconnect() -> str:
            attempts.append(True)
            return "success"

        def confirm(timeout: float) -> bool:
            confirmations.append(timeout)
            return True

        original_set_status = ctrl._set_status

        def stop_when_recovered(status: str) -> None:
            original_set_status(status)
            if status == "CONNECTED":
                ctrl._stop_event.set()

        monkeypatch.setattr(ctrl, "_reconnect", reconnect)
        monkeypatch.setattr(ctrl, "_confirm_internet_after_reconnect", confirm)
        monkeypatch.setattr(ctrl, "_set_status", stop_when_recovered)
        ctrl._watch_loop()

        assert attempts == [True]
        assert confirmations == [12.0]
        ctrl.close()

    def test_watch_loop_uses_fast_then_bounded_retry_backoff(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController(config=BotConfig(check_every=30))
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: False)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        monkeypatch.setattr(ctrl, "internet_ok", lambda: False)
        monkeypatch.setattr(ctrl, "_reconnect", lambda: "failed")
        delays: list[int] = []

        def capture_retry(seconds: int) -> None:
            delays.append(seconds)
            if len(delays) == 3:
                ctrl._stop_event.set()

        monkeypatch.setattr(ctrl, "_wait_for_retry", capture_retry)
        ctrl._watch_loop()

        assert delays == [1, 2, 4]
        ctrl.close()

    def test_watch_loop_probes_even_when_windows_reports_online(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("app.core._ONLINE_PROBE_INTERVAL", 0.1)
        monkeypatch.setattr("app.core._ONLINE_STATE_POLL_INTERVAL", 0.01)
        ctrl = BotController()
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: True)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        probe_calls: list[bool] = []
        reconnect_calls: list[bool] = []

        def failed_probe() -> bool:
            probe_calls.append(True)
            return False

        def failed_reconnect() -> str:
            reconnect_calls.append(True)
            return "failed"

        def stop_after_retry(_seconds: int) -> None:
            ctrl._stop_event.set()

        monkeypatch.setattr(ctrl, "internet_ok", failed_probe)
        monkeypatch.setattr(ctrl, "_reconnect", failed_reconnect)
        monkeypatch.setattr(ctrl, "_wait_for_retry", stop_after_retry)
        ctrl._watch_loop()

        assert probe_calls == [True, True]
        assert reconnect_calls == [True]
        ctrl.close()

    def test_watch_loop_one_failed_probe_is_enough_near_session_end(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("app.core._ONLINE_STATE_POLL_INTERVAL", 0.01)
        ctrl = BotController()
        monkeypatch.setattr(BotController, "portal_session_remaining", property(lambda _s: 10))
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: True)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        probes: list[float] = []
        reconnects: list[bool] = []

        def failed_probe() -> bool:
            probes.append(ctrl._probe_timeout)
            return False

        monkeypatch.setattr(ctrl, "internet_ok", failed_probe)
        monkeypatch.setattr(ctrl, "_reconnect", lambda: reconnects.append(True) or "failed")
        monkeypatch.setattr(ctrl, "_wait_for_retry", lambda _s: ctrl._stop_event.set())
        ctrl._watch_loop()

        assert probes == [1.0]  # one probe, shortened timeout
        assert reconnects == [True]
        ctrl.close()

    def test_watch_loop_waits_for_local_network_before_opening_portal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController()
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: False)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: False)
        probe_calls: list[bool] = []
        reconnect_calls: list[bool] = []
        retry_calls: list[tuple[int, bool]] = []

        def retry(seconds: int, *, wake_on_network: bool = False) -> None:
            retry_calls.append((seconds, wake_on_network))
            ctrl._stop_event.set()

        monkeypatch.setattr(ctrl, "internet_ok", lambda: probe_calls.append(True) or False)
        monkeypatch.setattr(ctrl, "_reconnect", lambda: reconnect_calls.append(True) or "failed")
        monkeypatch.setattr(ctrl, "_wait_for_retry", retry)
        ctrl._watch_loop()

        assert probe_calls == []
        assert reconnect_calls == []
        assert retry_calls == [(1, True)]
        ctrl.close()

    def test_watch_loop_rechecks_internet_when_windows_stays_stale_offline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("app.core._ONLINE_PROBE_INTERVAL", 0.1)
        monkeypatch.setattr("app.core._ONLINE_STATE_POLL_INTERVAL", 0.01)
        ctrl = BotController()
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: False)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        probe_results = iter((True, False))
        probe_calls: list[bool] = []
        reconnect_calls: list[bool] = []

        def probe() -> bool:
            probe_calls.append(True)
            return next(probe_results)

        def reconnect() -> str:
            reconnect_calls.append(True)
            return "failed"

        monkeypatch.setattr(ctrl, "internet_ok", probe)
        monkeypatch.setattr(ctrl, "_reconnect", reconnect)
        monkeypatch.setattr(
            ctrl,
            "_wait_for_retry",
            lambda _seconds: ctrl._stop_event.set(),
        )
        ctrl._watch_loop()

        assert probe_calls == [True, True]
        assert reconnect_calls == [True]
        ctrl.close()

    def test_connected_probe_interval_tightens_near_session_expiry(self) -> None:
        ctrl = BotController()
        ctrl.update_portal_session(40)
        assert ctrl._connected_probe_interval() == 5.0
        ctrl.update_portal_session(30)
        assert ctrl._connected_probe_interval() == 0.25
        ctrl.close()

    def test_manual_reconnect_opens_visible_browser_even_when_session_active(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("Connect to Internet")
        fake_driver = _FakeDriver({(By.ID, "acceptconnection_BannerOverflow"): [ready_btn]})
        cfg = BotConfig(wait_before_click=0, wait_after_click=0, max_wait=1, check_every=30)
        ctrl = BotController(config=cfg)
        ctrl.update_portal_session(77)
        with (
            mock.patch.object(ctrl, "_create_driver", return_value=fake_driver),
            mock.patch.object(ctrl, "_interruptible_sleep", return_value=False),
            mock.patch("app.core._NativeContinueCheck", return_value=None),
        ):
            assert ctrl.reconnect_now() == "success"
        assert fake_driver.clicked_elements == [ready_btn]
        assert fake_driver.quit_called is True
        assert fake_driver.maximize_count == 1
        ctrl.close()

    def test_running_bot_reuses_warmed_browser_between_reconnects(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        from selenium.webdriver.common.by import By

        ready_btn = _FakeElement("Connect to Internet")
        fake_driver = _FakeDriver({(By.ID, "connectToInternet"): [ready_btn]})
        ctrl = BotController(config=BotConfig(fast_login=False))  # warm reuse is the legacy mode
        release_worker = threading.Event()
        worker = threading.Thread(target=release_worker.wait, daemon=True)
        worker.start()
        ctrl._worker_thread = worker
        ctrl._start_browser_warmup()
        warm_profile: str | None = None

        try:
            with (
                mock.patch.object(ctrl, "_create_driver", return_value=fake_driver) as create_mock,
                mock.patch("app.core._NativeContinueCheck", return_value=None),
            ):
                assert ctrl.reconnect_now() == "success"
                warm_profile = ctrl._warm_profile_dir
                assert warm_profile is not None and Path(warm_profile).is_dir()
                assert ctrl.reconnect_now() == "success"
                assert create_mock.call_count == 1

            assert fake_driver.visited_urls == ["http://awifi.vn/", "http://awifi.vn/"]
            assert fake_driver.quit_called is False
        finally:
            release_worker.set()
            ctrl.stop()

        assert fake_driver.quit_called is True
        assert warm_profile is not None and not Path(warm_profile).exists()

    def test_watch_loop_does_not_wait_out_active_timer_when_offline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController()
        ctrl.update_portal_session(77)
        monkeypatch.setattr(ctrl, "system_internet_available", lambda: False)
        monkeypatch.setattr(ctrl, "system_network_available", lambda: True)
        monkeypatch.setattr(ctrl, "internet_ok", lambda: False)
        attempts: list[bool] = []

        def reconnect() -> str:
            attempts.append(True)
            ctrl._stop_event.set()
            return "failed"

        monkeypatch.setattr(ctrl, "_reconnect", reconnect)
        ctrl._watch_loop()
        assert attempts == [True]
        ctrl.close()

    def test_controller_reconnect_now_busy_when_locked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        ctrl = BotController()
        acquired = ctrl._reconnect_lock.acquire(blocking=False)
        assert acquired is True
        try:
            result = ctrl.reconnect_now()
            assert result == "busy"
        finally:
            ctrl._reconnect_lock.release()
            ctrl.close()

    def test_web_ui_check_network_offloaded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            started = threading.Event()
            release = threading.Event()

            def slow_check():
                started.set()
                release.wait(timeout=2)
                return True

            monkeypatch.setattr(bridge.controller, "internet_ok", slow_check)
            res = bridge.check_network()
            assert res["ok"] is True
            assert res["checking"] is True
            assert started.wait(timeout=1.0)
            # second call while checking
            res2 = bridge.check_network()
            assert res2["ok"] is True
            assert res2["checking"] is True
            release.set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                st = bridge.get_state()
                if not st["checking_network"]:
                    break
                time.sleep(0.05)
            assert bridge.get_state()["checking_network"] is False
        finally:
            bridge.shutdown()

    def test_controller_log_redaction_in_app_log(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        logs: list[str] = []
        ctrl = BotController(on_log=logs.append)
        ctrl._log("Portal aa:bb:cc:dd:ee:ff chap_id=secret123 sessionId=sess999")
        ctrl.close()

        assert logs
        joined_logs = "\n".join(logs)
        assert "aa:bb:cc:dd:ee:ff" not in joined_logs
        assert "secret123" not in joined_logs
        assert "sess999" not in joined_logs
        assert "[REDACTED_MAC]" in joined_logs
        assert "[REDACTED]" in joined_logs

        disk_log = (tmp_path / "AWINGAutoConnect" / "app.log").read_text(encoding="utf-8")
        assert "aa:bb:cc:dd:ee:ff" not in disk_log
        assert "secret123" not in disk_log
        assert "sess999" not in disk_log


# ---------------------------------------------------------------------------
# Packaging & standalone .exe smoke tests
# ---------------------------------------------------------------------------


class TestWebUIBridge:
    @pytest.mark.parametrize(("stored_wait", "expected_wait"), [(10, 0), (8, 8)])
    def test_legacy_default_wait_migrates_to_zero(
        self,
        stored_wait: int,
        expected_wait: int,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.web_ui import WebUIBridge

        legacy = {"wait_before_click": stored_wait}
        monkeypatch.setattr("app.web_ui.load_config", lambda: dict(legacy))
        monkeypatch.setattr("app.web_ui.save_config", lambda cfg: None)
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            assert bridge.controller.config.wait_before_click == expected_wait
            assert bridge.cfg["wait_before_click"] == expected_wait
            assert bridge.cfg["fast_reconnect_defaults_v1"] is True
        finally:
            bridge.shutdown()

    def test_tray_hide_suspends_webview_once_per_state_change(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            win = mock.Mock(native=None)  # no WebView2 control: every WebView call is a no-op
            bridge.attach_window(win)
            calls: list[bool] = []
            monkeypatch.setattr(bridge, "_suspend_webview", calls.append)
            bridge._set_tray_window_hidden(False)  # visible window, never paused: no WebView call
            bridge._set_tray_window_hidden(True)
            bridge._set_tray_window_hidden(True)  # unchanged: ignored
            bridge._set_tray_window_hidden(False)
            assert calls == [True, False]
            win.evaluate_js.assert_not_called()  # never block on the page from Python
        finally:
            bridge.shutdown()

    def test_set_theme_persists_and_rejects_unknown_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            assert bridge.get_state()["theme"] == "light"
            assert bridge.set_theme("dark") == {"ok": True}
            assert bridge.get_state()["theme"] == "dark"
            assert bridge.set_theme("neon") == {"ok": False}
            assert bridge.get_state()["theme"] == "dark"
        finally:
            bridge.shutdown()
        again = WebUIBridge(auto_start_bot=False)  # a fresh start reads the saved choice
        try:
            assert again.get_state()["theme"] == "dark"
        finally:
            again.shutdown()

    def test_fast_login_toggle_saves_and_keeps_value_when_omitted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            assert bridge.get_state()["fast_login"] is True
            with mock.patch("app.web_ui.set_autostart"):
                res = bridge.save_settings(45, 0, False, "", True, False)
                assert res["ok"] is True and res["state"]["fast_login"] is False
                assert bridge.controller.config.fast_login is False
                # Omitted -> unchanged; invalid type -> rejected.
                assert bridge.save_settings(45, 0, False)["state"]["fast_login"] is False
                assert bridge.save_settings(45, 0, False, "", True, "no")["ok"] is False
        finally:
            bridge.shutdown()

    def test_icon_exists_and_html_is_offline(self) -> None:
        from app.web_ui import LIQUID_GLASS_HTML, get_icon_path

        icon = get_icon_path()
        assert icon is not None and icon.is_file()
        assert icon.stat().st_size > 100
        # Ensure zero external CDN references so Liquid Glass UI works 100% offline.
        assert "http://" not in LIQUID_GLASS_HTML
        assert "https://" not in LIQUID_GLASS_HTML

    def test_web_ui_bridge_pin_lock_and_security_guards(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        bridge = WebUIBridge(auto_start_bot=False)
        try:
            state = bridge.get_state()
            assert state["status"] == "STOPPED"
            assert state["locked"] is False
            assert state["has_pin"] is False
            assert state["checking_network"] is False

            # Cannot lock before setting PIN.
            res = bridge.toggle_lock()
            assert res["ok"] is False
            assert res.get("need_set_pin") is True

            # Set PIN validation.
            assert bridge.set_pin("", "12", "12")["ok"] is False
            assert bridge.set_pin("", "1234", "9999")["ok"] is False
            assert bridge.set_pin("", "1234", "1234")["ok"] is True
            assert bridge.get_state()["has_pin"] is True

            # Lock controls.
            assert bridge.toggle_lock()["ok"] is True
            assert bridge.get_state()["locked"] is True

            # Native close is vetoed while locked.
            assert bridge.on_closing() is False
            assert bridge.request_close("0000")["ok"] is False

            # Manual reconnect and starting a stopped bot also need a PIN while locked.
            denied = bridge.reconnect_now("")
            assert denied["ok"] is False and denied["need_pin"] is True
            assert bridge.reconnect_now("0000")["ok"] is False
            assert bridge.toggle_bot(pin="")["ok"] is False

            # Settings change rejected without valid PIN while locked.
            with mock.patch("app.web_ui.set_autostart"):
                assert bridge.save_settings(45, 8, False, pin="")["ok"] is False
                assert bridge.save_settings(45, 8, False, pin="0000")["ok"] is False
                # Out-of-bounds rejected even with valid PIN.
                assert bridge.save_settings(1, 8, False, pin="1234")["ok"] is False
                assert bridge.save_settings(45, 61, False, pin="1234")["ok"] is False
                # Valid PIN and bounds succeed.
                ok_res = bridge.save_settings(45, 0, False, pin="1234")
                assert ok_res["ok"] is True
                assert ok_res["state"]["check_every"] == 45
                assert ok_res["state"]["wait_before_click"] == 0

            # Turning a bot ON or OFF while locked requires valid PIN.
            with mock.patch.object(bridge.controller, "internet_ok", return_value=True):
                assert bridge.toggle_bot(pin="1234")["ok"] is True
                assert bridge.controller.is_running is True
                assert bridge.toggle_bot(pin="")["ok"] is False
                assert bridge.toggle_bot(pin="0000")["ok"] is False
                assert bridge.toggle_bot(pin="1234")["ok"] is True
                assert bridge.controller.is_running is False

            # Unlock rejects wrong PIN and accepts right PIN.
            assert bridge.toggle_lock(pin="0000")["ok"] is False
            assert bridge.toggle_lock(pin="1234")["ok"] is True
            assert bridge.get_state()["locked"] is False

            # Close succeeds when unlocked.
            assert bridge.on_closing() is True
        finally:
            bridge.shutdown()

    def test_web_ui_bridge_fails_closed_on_corrupted_dpapi_pin(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.web_ui import WebUIBridge

        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        (get_app_dir() / "config.json").write_text(
            json.dumps(
                {
                    "locked": True,
                    "pin_salt": {"__dpapi__": "bm90LWRlY3J5cHRhYmxl"},
                    "pin_hash": {"__dpapi__": "bm90LWRlY3J5cHRhYmxl"},
                }
            ),
            encoding="utf-8",
        )
        with mock.patch("app.security.dpapi_unprotect", side_effect=OSError("DPAPI failed")):
            bridge = WebUIBridge(auto_start_bot=False)
        try:
            assert bridge.get_state()["locked"] is True
            assert bridge.toggle_lock("1234")["ok"] is False
            assert bridge.set_pin("", "1234", "1234")["ok"] is False
            assert bridge.reconnect_now("")["ok"] is False
            assert bridge.toggle_bot("")["ok"] is False
            assert "DPAPI" in "\n".join(bridge.get_state()["logs"])
        finally:
            bridge.shutdown()


@pytest.mark.release
class TestPackagingAndSmoke:
    def test_exe_and_sha256_exist_and_match(self) -> None:
        assert EXE_PATH.is_file(), f"Missing executable: {EXE_PATH}"
        assert EXE_PATH.stat().st_size > 1_000_000, "Executable unexpectedly small"
        assert SHA256_PATH.is_file(), f"Missing checksum file: {SHA256_PATH}"

        sha_line = SHA256_PATH.read_text(encoding="utf-8").strip()
        expected_hash = sha_line.split()[0].lower()
        assert len(expected_hash) == 64

        hasher = hashlib.sha256()
        with EXE_PATH.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                hasher.update(chunk)
        actual_hash = hasher.hexdigest().lower()

        assert actual_hash == expected_hash

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows .exe smoke test")
    def test_exe_launches_cleanly_without_crashing(self, tmp_path: Path) -> None:
        env = os.environ.copy()
        env["LOCALAPPDATA"] = str(tmp_path)

        proc = subprocess.Popen(
            [str(EXE_PATH)],
            cwd=str(EXE_PATH.parent),
            env=env,
        )
        try:
            # onedir: starts the web UI straight from the install folder.
            time.sleep(4.0)
            rc = proc.poll()
            assert rc is None, f"AWINGAutoConnect.exe exited prematurely with code {rc}"
        finally:
            # Terminate ONLY the spawned test .exe process tree (never touch python.exe/connect.py).
            if proc.poll() is None:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
