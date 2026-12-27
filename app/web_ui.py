"""AWING Auto-Connect Liquid Glass Desktop UI powered by pywebview (Edge WebView2)."""

from __future__ import annotations

import collections
import ctypes
import os
import sys
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.about import get_about_details
from app.core import BotConfig, BotController
from app.portal import read_session_remaining_seconds
from app.security import (
    ALLOWED_CHECK_HOSTS,
    ALLOWED_PORTAL_HOSTS,
    DPAPI_DECRYPT_FAILED,
    get_app_dir,
    get_autostart,
    hash_pin,
    load_config,
    save_config,
    set_autostart,
    validate_url,
    verify_pin,
)
from app.updater import UpdateService, launch_installer

MAX_LOG_LINES = 1000
MIN_PIN_LENGTH = 4


def get_icon_path() -> Path | None:
    """Locate app/icon.ico in both source tree and frozen PyInstaller bundle."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "app" / "icon.ico")
        candidates.append(Path(meipass) / "icon.ico")
    here = Path(__file__).resolve().parent
    candidates.append(here / "icon.ico")
    for p in candidates:
        if p.is_file():
            return p
    return None


def _set_titlebar(hwnd: int, dark: bool) -> None:
    """Match the native title bar to the page theme (Windows 10 1809+/11)."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwm = ctypes.windll.dwmapi
        value = ctypes.c_int(1 if dark else 0)
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
        # Windows 11: caption / text colour (COLORREF 0x00BBGGRR) to match the page.
        colours = ((35, 0x00251C14), (36, 0x00F8F4F1)) if dark else ((35, 0x00FBFAFA), (36, 0x00221B1B))
        for attr, colour in colours:
            c = ctypes.c_int(colour)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c), ctypes.sizeof(c))
    except Exception:
        pass


def _apply_win32_chrome(hwnd: int, icon_path: Path | None, dark: bool = False) -> None:
    """Apply the Windows title bar theme and the custom window icon to a native HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    _set_titlebar(hwnd, dark)

    if icon_path and icon_path.is_file():
        try:
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            LR_DEFAULTSIZE = 0x0040
            WM_SETICON = 0x0080
            user32 = ctypes.windll.user32
            hicon_big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            hicon_small = user32.LoadImageW(
                None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE
            )
            if not hicon_big:
                hicon_big = user32.LoadImageW(
                    None, str(icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
                )
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, hicon_big)
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, hicon_small)
        except Exception:
            pass


def _find_window_hwnd(title: str) -> int:
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.FindWindowW(None, title) or 0)
    except Exception:
        return 0


WINDOW_TITLE = "AWING Auto-Connect"


class WebUIBridge:
    """Thread-safe Python bridge exposed to the Liquid Glass WebView2 frontend.

    All security checks (PBKDF2 PIN verification, URL allowlist validation,
    bounds checks, and lock guards) are enforced strictly on the Python side.
    """

    def __init__(self, auto_start_bot: bool = False) -> None:
        self._lock = threading.RLock()
        self._logs: collections.deque[str] = collections.deque(maxlen=MAX_LOG_LINES)
        self._window: Any = None
        self._tray_icon: Any = None
        self._tray_window_hidden = False
        self._webview_paused = False
        self._repaint_timers: list[threading.Timer] = []
        self._allow_close = False
        self._auto_start_bot = auto_start_bot

        self.cfg: dict[str, Any] = self._safe_load_config()
        if not isinstance(self.cfg.get("close_to_tray", True), bool):
            self.cfg["close_to_tray"] = True
        self.locked: bool = bool(self.cfg.get("locked", False) and self._has_pin())
        if DPAPI_DECRYPT_FAILED in (self.cfg.get("pin_hash"), self.cfg.get("pin_salt")):
            self._append_log(
                "Cảnh báo: không giải mã được cấu hình PIN (DPAPI); khóa vẫn được giữ. "
                "Xóa config.json nếu cần đặt lại PIN."
            )

        bot_config = self._build_bot_config_from_cfg(self.cfg)
        self.controller = BotController(
            config=bot_config,
            on_status=self._on_status,
            on_log=self._on_log,
        )
        self._portal_session_stop = threading.Event()
        self._portal_session_thread = threading.Thread(
            target=self._portal_session_loop,
            name="AWINGPortalSessionMonitor",
            daemon=True,
        )
        self._portal_session_thread.start()
        self.updater = UpdateService(on_log=self._append_log)
        self.updater.start()
        if getattr(sys, "frozen", False) and bool(self.cfg.get("autostart", False)):
            try:
                set_autostart(True, extra_args="--minimized")
            except Exception as exc:
                self._append_log(f"Không thể đồng bộ tự khởi động: {exc}")
        self._append_log("Ứng dụng đã sẵn sàng.")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def attach_window(self, window: Any) -> None:
        self._window = window

    def _set_tray_icon(self, icon: Any) -> None:
        self._tray_icon = icon
        self._refresh_tray_menu()

    def _set_tray_window_hidden(self, hidden: bool) -> None:
        self._tray_window_hidden = hidden
        self._refresh_tray_menu()
        # Only talk to the WebView when the state really changes: a visible window that was
        # never paused/suspended must not get cross-thread Resume()/Suspend calls.
        if hidden == self._webview_paused:
            return
        self._webview_paused = hidden
        self._suspend_webview(hidden)  # the page pauses itself (document.hidden)
        if not hidden:
            self._schedule_repaint()  # a resumed WebView2 sometimes draws only part of the page

    def _on_webview_ui(self, fn: Callable[[Any, Any], None]) -> None:
        """Run fn(webview_control, core_webview2) on the WinForms UI thread. Best effort."""
        try:
            wv = getattr(getattr(self._window, "native", None), "webview", None)
            if wv is None:
                return
            from System import Func, Object  # type: ignore  # pythonnet

            def _run() -> None:
                try:
                    # CoreWebView2 may only be read on the UI thread (it throws anywhere else).
                    core = wv.CoreWebView2
                    if core is not None:
                        fn(wv, core)
                except Exception:
                    pass

            # BeginInvoke (fire and forget), never Invoke: Invoke blocks this thread while it holds
            # the GIL, and the UI thread needs the GIL to run pywebview's Python event handlers
            # (resize/restored) -> deadlock ("Not Responding").
            wv.BeginInvoke(Func[Object](lambda: _run()))
        except Exception:
            pass

    def _suspend_webview(self, suspend: bool) -> None:
        """Suspend/resume the WebView2 renderer so a tray-hidden window gives its RAM back
        (~540 MB -> ~190 MB in total measured). WebView2 only suspends while its controller's
        IsVisible is false, and the WinForms control doesn't expose the controller, so it is
        reached by reflection (pywebview internals; any failure just means no saving)."""

        def _apply(wv: Any, core: Any) -> None:
            from System.Reflection import BindingFlags  # type: ignore  # pythonnet

            flags = BindingFlags.NonPublic | BindingFlags.Instance
            controller = wv.GetType().GetField("_coreWebView2Controller", flags).GetValue(wv)
            if suspend:
                controller.IsVisible = False
                core.TrySuspendAsync()
            else:
                core.Resume()
                controller.IsVisible = True

        self._on_webview_ui(_apply)

    def _on_window_restored(self) -> None:
        """pywebview 'restored' event. After minimize -> restore WebView2 can stay blank (only the
        window background shows); redraw it a few times, since a single early try is not always
        enough. Only Python events trigger it: letting the page ask (visibilitychange) loops,
        because the redraw itself changes the page's visibility."""
        self._schedule_repaint()

    def _schedule_repaint(self) -> None:
        with self._lock:
            for old_timer in self._repaint_timers:
                old_timer.cancel()
            self._repaint_timers = [
                threading.Timer(delay, self._repaint_webview) for delay in (0.4, 1.2, 2.5, 4.0)
            ]
            for timer in self._repaint_timers:
                timer.daemon = True
                timer.start()

    def _repaint_webview(self) -> None:
        def _redraw(wv: Any, _core: Any) -> None:
            # Both nudges force WebView2 to present a new frame (each fixed it in tests, neither
            # alone every time): toggle the control's visibility, then change its size by 1 px.
            wv.Visible = False
            wv.Visible = True
            size = wv.Size
            wv.Size = type(size)(size.Width - 1, size.Height - 1)
            wv.Size = size

        self._on_webview_ui(_redraw)

    def _refresh_tray_menu(self) -> None:
        icon = self._tray_icon
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def _safe_load_config(self) -> dict[str, Any]:
        try:
            data = load_config()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _safe_save_config(self) -> None:
        try:
            save_config(self.cfg)
        except Exception as exc:
            self._append_log(f"[UI] Lỗi lưu cấu hình: {exc}")

    def _has_pin(self) -> bool:
        return bool(self.cfg.get("pin_salt") and self.cfg.get("pin_hash"))

    def _verify_pin_locked(self, pin: str) -> bool:
        if not self.locked or not self._has_pin():
            return True
        if not isinstance(pin, str) or not pin.strip():
            return False
        return verify_pin(pin.strip(), str(self.cfg["pin_salt"]), str(self.cfg["pin_hash"]))

    def _build_bot_config_from_cfg(self, cfg: dict[str, Any]) -> BotConfig:
        defaults = BotConfig()
        if not cfg.get("fast_reconnect_defaults_v1"):
            # v1.1's default added ten seconds after the portal button was
            # ready. Remove that legacy default while preserving custom delays.
            if cfg.get("wait_before_click") in (None, 10):
                cfg["wait_before_click"] = defaults.wait_before_click
            cfg["fast_reconnect_defaults_v1"] = True
            self._safe_save_config()

        portal_url = str(cfg.get("portal_url", defaults.portal_url))
        check_url = str(cfg.get("check_url", defaults.check_url))

        # Older releases opened a local status page or AWING's portal directly.
        # Start at AWING's HTTP trigger domain so the AP can add captive context.
        if portal_url.strip().rstrip("/").casefold() in {
            "http://192.168.200.1",
            "http://v1.awingconnect.vn",
        }:
            portal_url = defaults.portal_url
            cfg["portal_url"] = portal_url
            self._safe_save_config()

        try:
            portal_url = validate_url(portal_url, ALLOWED_PORTAL_HOSTS)
        except ValueError:
            portal_url = defaults.portal_url

        try:
            check_url = validate_url(check_url, ALLOWED_CHECK_HOSTS)
        except ValueError:
            check_url = defaults.check_url

        try:
            check_every = max(5, min(3600, int(cfg.get("check_every", defaults.check_every))))
        except (TypeError, ValueError):
            check_every = defaults.check_every

        try:
            wait_before_click = max(
                0, min(60, int(cfg.get("wait_before_click", defaults.wait_before_click)))
            )
        except (TypeError, ValueError):
            wait_before_click = defaults.wait_before_click

        return BotConfig(
            portal_url=portal_url,
            check_url=check_url,
            check_text=defaults.check_text,
            wait_before_click=wait_before_click,
            max_wait=defaults.max_wait,
            wait_after_click=defaults.wait_after_click,
            check_every=check_every,
            fast_login=bool(cfg.get("fast_login", defaults.fast_login)),
        )

    def _append_log(self, line: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        formatted = line if (line.startswith("[") and "]" in line[:12]) else f"[{ts}] {line}"
        with self._lock:
            self._logs.append(formatted)

    def _on_status(self, _status: str) -> None:
        pass

    def _on_log(self, message: str) -> None:
        self._append_log(str(message))

    def _get_autostart_cached(self, *, refresh: bool = False) -> bool:
        with self._lock:
            cached = self.cfg.get("autostart_cached")
            if (not refresh) and isinstance(cached, bool):
                return cached
        try:
            val = bool(get_autostart())
        except Exception:
            with self._lock:
                val = bool(self.cfg.get("autostart", False))
        with self._lock:
            self.cfg["autostart_cached"] = val
            self.cfg["autostart"] = val
        return val

    # ------------------------------------------------------------------
    # Native window lifecycle
    # ------------------------------------------------------------------
    def on_closing(self) -> bool:
        """Called by pywebview before closing the window. Return False to veto."""
        with self._lock:
            if self.locked and self._has_pin() and not self._allow_close:
                win = self._window
                if win is not None:
                    try:
                        win.evaluate_js(
                            "window.__openClosePinModal && window.__openClosePinModal()"
                        )
                    except Exception:
                        pass
                return False
        self.shutdown()
        return True

    def shutdown(self) -> None:
        self._portal_session_stop.set()
        if self._portal_session_thread.is_alive():
            self._portal_session_thread.join(timeout=2.0)
        try:
            self.updater.stop()
        except Exception:
            pass
        try:
            self.controller.stop()
        except Exception:
            pass

    def _portal_session_loop(self) -> None:
        """Refresh the local portal's session expiry without probing public Internet."""
        previous_state: str | None = None
        while not self._portal_session_stop.is_set():
            remaining = read_session_remaining_seconds()
            self.controller.update_portal_session(remaining)
            state = "unavailable" if remaining is None else "active" if remaining > 0 else "expired"
            if state != previous_state:
                if state == "active" and remaining is not None:
                    minutes, seconds = divmod(remaining, 60)
                    self._append_log(f"Phiên Wi-Fi còn {minutes:02d}:{seconds:02d}.")
                elif state == "expired":
                    self._append_log("Phiên Wi-Fi đã hết hạn.")
                elif previous_state == "active":
                    self._append_log("Không đọc được thời hạn phiên Wi-Fi.")
                previous_state = state
            self._portal_session_stop.wait(timeout=10.0)

    def check_updates(self) -> dict[str, Any]:
        return self.updater.check_now()

    def restart_to_update(self, pin: str = "") -> dict[str, Any]:
        with self._lock:
            if not self._verify_pin_locked(pin):
                return {
                    "ok": False,
                    "need_pin": True,
                    "error": "Mã PIN không đúng."
                    if pin
                    else "Cần nhập mã PIN để cập nhật và khởi động lại.",
                }
            installer = self.updater.installer_path()
            if installer is None:
                return {"ok": False, "error": "Bản cập nhật chưa sẵn sàng."}
            self._allow_close = True

        try:
            launch_installer(installer)
        except Exception as exc:
            with self._lock:
                self._allow_close = False
            return {"ok": False, "error": f"Không thể khởi chạy bộ cài cập nhật: {exc}"}

        self._append_log("Đang cài bản cập nhật...")
        self.shutdown()
        window = self._window
        if window is not None:
            threading.Thread(target=window.destroy, daemon=True, name="AWINGUpdateRestart").start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # JS-to-Python API (exposed via pywebview js_api)
    # ------------------------------------------------------------------
    def set_theme(self, mode: str) -> dict[str, Any]:
        """Remember the light/dark choice and restyle the native title bar."""
        if mode not in ("light", "dark"):
            return {"ok": False}
        self.cfg["theme"] = mode
        self._safe_save_config()
        _set_titlebar(_find_window_hwnd(WINDOW_TITLE), mode == "dark")
        return {"ok": True}

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            autostart = self._get_autostart_cached(refresh=False)
            countdown_label, remaining_seconds = self.controller.countdown
            session_remaining = self.controller.portal_session_remaining
            session_known = self.controller.portal_session_known
            return {
                "status": self.controller.status,
                "is_running": self.controller.is_running,
                "countdown_label": countdown_label,
                "remaining_seconds": remaining_seconds,
                "portal_session_remaining_seconds": session_remaining,
                "portal_session_status": (
                    "checking"
                    if not session_known
                    else "unavailable"
                    if session_remaining is None
                    else "active"
                    if session_remaining > 0
                    else "expired"
                ),
                "last_check": self.controller.last_check or "Chưa kiểm tra",
                "reconnect_count": self.controller.reconnect_count,
                "locked": self.locked,
                "has_pin": self._has_pin(),
                "check_every": self.controller.config.check_every,
                "wait_before_click": self.controller.config.wait_before_click,
                "autostart": autostart,
                "close_to_tray": self.cfg.get("close_to_tray", True),
                "theme": "dark" if self.cfg.get("theme") == "dark" else "light",
                "fast_login": self.controller.config.fast_login,
                "checking_network": bool(self.cfg.get("_checking_network", False)),
                "logs": list(self._logs),
                "update": self.updater.state(),
            }

    def toggle_bot(self, pin: str = "") -> dict[str, Any]:
        with self._lock:
            if self.controller.is_running:
                if not self._verify_pin_locked(pin):
                    return {
                        "ok": False,
                        "need_pin": True,
                        "error": "Mã PIN không đúng." if pin else "Cần nhập mã PIN để tắt bot.",
                    }
                self.controller.stop()
                self._refresh_tray_menu()
                return {"ok": True, "state": self.get_state()}
            else:
                if not self._verify_pin_locked(pin):
                    return {
                        "ok": False,
                        "need_pin": True,
                        "error": "Mã PIN không đúng." if pin else "Cần nhập mã PIN để bật bot.",
                    }
                self.controller.start()
                self._refresh_tray_menu()
                return {"ok": True, "state": self.get_state()}

    def reconnect_now(self, pin: str = "") -> dict[str, Any]:
        with self._lock:
            if self.locked and not self._verify_pin_locked(pin):
                return {
                    "ok": False,
                    "need_pin": True,
                    "error": "Mã PIN không đúng." if pin else "Nhập mã PIN để kết nối lại.",
                }
        self._append_log("Đang kết nối lại...")

        def _worker() -> None:
            try:
                result = self.controller.reconnect_now()
                if result == "busy":
                    self._append_log("Đang có lần kết nối khác chạy.")
                elif result == "failed":
                    self._append_log("Kết nối lại thất bại.")
                elif result == "stopped":
                    self._append_log("Đã dừng kết nối lại.")
            except Exception as exc:
                self._append_log(f"Lỗi kết nối lại: {exc}")

        threading.Thread(target=_worker, daemon=True, name="AWINGReconnectNow").start()
        return {"ok": True, "state": self.get_state()}

    def check_network(self) -> dict[str, Any]:
        with self._lock:
            if self.cfg.get("_checking_network"):
                return {"ok": True, "checking": True, "state": self.get_state()}
            self.cfg["_checking_network"] = True

        self._append_log("Đang kiểm tra Internet...")

        def _worker() -> None:
            try:
                connected = bool(self.controller.internet_ok())
                if connected:
                    self._append_log("Internet đang hoạt động.")
                else:
                    self._append_log("Chưa có Internet. Cần đăng nhập Wi-Fi.")
            except Exception as exc:
                self._append_log(f"Lỗi kiểm tra Internet: {exc}")
            finally:
                with self._lock:
                    self.cfg["_checking_network"] = False

        threading.Thread(target=_worker, daemon=True, name="AWINGCheckNetwork").start()
        return {"ok": True, "checking": True, "state": self.get_state()}

    def get_about_info(self) -> dict[str, Any]:
        return {"name": "AWING Auto-Connect", "details": get_about_details()}

    def save_settings(
        self,
        check_every: Any,
        wait_before_click: Any,
        autostart: Any,
        pin: str = "",
        close_to_tray: Any = True,
        fast_login: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._verify_pin_locked(pin):
                return {
                    "ok": False,
                    "need_pin": True,
                    "error": "Mã PIN không đúng." if pin else "Cần nhập mã PIN để lưu cài đặt.",
                }

            try:
                ce = int(check_every)
                wb = int(wait_before_click)
            except (TypeError, ValueError):
                return {"ok": False, "error": "Thông số thời gian phải là số nguyên hợp lệ."}

            if not (5 <= ce <= 3600):
                return {"ok": False, "error": "Thời gian chờ thử lại phải từ 5 đến 3600 giây."}
            if not (0 <= wb <= 60):
                return {"ok": False, "error": "Thời gian chờ trước khi bấm phải từ 0 đến 60 giây."}
            if not isinstance(close_to_tray, bool):
                return {"ok": False, "error": "Tùy chọn khi đóng ứng dụng không hợp lệ."}

            defaults = BotConfig()
            if fast_login is None:
                fast_login = bool(self.cfg.get("fast_login", defaults.fast_login))
            elif not isinstance(fast_login, bool):
                return {"ok": False, "error": "Tùy chọn đăng nhập HTTP không hợp lệ."}
            try:
                portal_url = validate_url(
                    str(self.cfg.get("portal_url", defaults.portal_url)), ALLOWED_PORTAL_HOSTS
                )
                check_url = validate_url(
                    str(self.cfg.get("check_url", defaults.check_url)), ALLOWED_CHECK_HOSTS
                )
            except ValueError as exc:
                return {"ok": False, "error": f"URL không hợp lệ: {exc}"}

            new_bot_cfg = BotConfig(
                portal_url=portal_url,
                check_url=check_url,
                check_text=defaults.check_text,
                wait_before_click=wb,
                max_wait=defaults.max_wait,
                wait_after_click=defaults.wait_after_click,
                check_every=ce,
                fast_login=fast_login,
            )

            autostart_enabled = bool(autostart)
            warning_msg = ""
            try:
                set_autostart(autostart_enabled, extra_args="--minimized")
            except Exception as exc:
                warning_msg = f"Không thể cập nhật tự khởi động: {exc}"

            self.cfg["check_every"] = ce
            self.cfg["wait_before_click"] = wb
            self.cfg["autostart"] = autostart_enabled
            self.cfg["autostart_cached"] = autostart_enabled
            self.cfg["close_to_tray"] = close_to_tray
            self.cfg["fast_login"] = fast_login
            self.cfg["portal_url"] = portal_url
            self.cfg["check_url"] = check_url
            self._safe_save_config()

            self.controller.update_config(new_bot_cfg)
            self._append_log("Đã lưu cài đặt.")
            return {"ok": True, "warning": warning_msg, "state": self.get_state()}

    def set_pin(self, current_pin: str, new_pin: str, confirm_pin: str) -> dict[str, Any]:
        with self._lock:
            cur = (current_pin or "").strip() if isinstance(current_pin, str) else ""
            npin = (new_pin or "").strip() if isinstance(new_pin, str) else ""
            cpin = (confirm_pin or "").strip() if isinstance(confirm_pin, str) else ""

            if self._has_pin():
                if not verify_pin(cur, str(self.cfg["pin_salt"]), str(self.cfg["pin_hash"])):
                    return {"ok": False, "error": "Mã PIN hiện tại không đúng."}

            if len(npin) < MIN_PIN_LENGTH:
                return {"ok": False, "error": f"Mã PIN phải có ít nhất {MIN_PIN_LENGTH} ký tự."}
            if npin != cpin:
                return {"ok": False, "error": "Mã PIN xác nhận không khớp."}

            salt_hex, hash_hex = hash_pin(npin)
            self.cfg["pin_salt"] = salt_hex
            self.cfg["pin_hash"] = hash_hex
            self._safe_save_config()
            self._append_log("Đã cập nhật mã PIN bảo vệ.")
            return {"ok": True, "state": self.get_state()}

    def toggle_lock(self, pin: str = "") -> dict[str, Any]:
        with self._lock:
            if not self.locked:
                if not self._has_pin():
                    return {
                        "ok": False,
                        "need_set_pin": True,
                        "error": "Vui lòng đặt mã PIN trước khi khóa.",
                    }
                self.locked = True
                self.cfg["locked"] = True
                self._safe_save_config()
                self._append_log("Đã khóa điều khiển bằng mã PIN.")
                return {"ok": True, "state": self.get_state()}
            else:
                if not self._verify_pin_locked(pin):
                    return {
                        "ok": False,
                        "need_pin": True,
                        "error": "Mã PIN không đúng."
                        if pin
                        else "Nhập mã PIN để mở khóa điều khiển.",
                    }
                self.locked = False
                self.cfg["locked"] = False
                self._safe_save_config()
                self._append_log("Đã mở khóa điều khiển.")
                return {"ok": True, "state": self.get_state()}

    def request_close(self, pin: str = "") -> dict[str, Any]:
        with self._lock:
            if self.locked and self._has_pin():
                if not self._verify_pin_locked(pin):
                    return {
                        "ok": False,
                        "need_pin": True,
                        "error": "Mã PIN không đúng." if pin else "Nhập mã PIN để thoát ứng dụng.",
                    }
            self._allow_close = True

        self.shutdown()
        win = self._window
        if win is not None:
            threading.Thread(target=win.destroy, daemon=True).start()
        return {"ok": True}

    def clear_logs(self) -> dict[str, Any]:
        with self._lock:
            self._logs.clear()
        return {"ok": True, "state": self.get_state()}

    def open_log_folder(self) -> dict[str, Any]:
        try:
            app_dir = get_app_dir()
            app_dir.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(app_dir))  # type: ignore[attr-defined]
            return {"ok": True, "path": str(app_dir)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Self-contained Liquid Glass page: app/web/{index.html,style.css,app.js}
# (zero external CDNs, 100% offline). pywebview gets one inlined string.
# ---------------------------------------------------------------------------
def _web_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    base = Path(meipass) / "app" if meipass else Path(__file__).resolve().parent
    return base / "web"


def _load_page() -> str:
    web = _web_dir()
    read = lambda name: (web / name).read_text(encoding="utf-8")  # noqa: E731
    return read("index.html").replace("@@STYLE@@\n", read("style.css")).replace("@@SCRIPT@@\n", read("app.js"))


LIQUID_GLASS_HTML = _load_page()


def _load_tray_image(icon_path: Path | None):
    try:
        from PIL import Image  # type: ignore

        if icon_path and icon_path.is_file():
            return Image.open(icon_path)
        # Fallback: simple generated icon
        img = Image.new("RGBA", (64, 64), (14, 165, 233, 255))
        return img
    except Exception:
        return None


def _start_tray(bridge: WebUIBridge, window: Any, icon_path: Path | None):
    """Start system tray icon (pystray). Returns the icon object or None."""
    try:
        import pystray  # type: ignore
    except Exception:
        return None

    image = _load_tray_image(icon_path)
    if image is None:
        return None

    def _show(_icon=None, _item=None):
        try:
            window.show()
            bridge._set_tray_window_hidden(False)
        except Exception:
            pass

    def _hide(_icon=None, _item=None):
        try:
            window.hide()
            bridge._set_tray_window_hidden(True)
        except Exception:
            pass

    def _toggle_window(_icon=None, _item=None):
        if bridge._tray_window_hidden:
            _show(_icon, _item)
        else:
            _hide(_icon, _item)

    def _toggle_bot(_icon=None, _item=None):
        try:
            # When locked and bot is running, toggling means "stop" which requires PIN.
            if bridge.controller.is_running and bridge.locked and bridge._has_pin():
                try:
                    window.show()
                    bridge._set_tray_window_hidden(False)
                except Exception:
                    pass
                try:
                    window.evaluate_js("window.__requestStopBot && window.__requestStopBot()")
                except Exception:
                    pass
                return
            res = bridge.toggle_bot("")
            if not res.get("ok") and res.get("need_pin"):
                window.show()
                bridge._set_tray_window_hidden(False)
                window.evaluate_js("window.__requestToggleBot && window.__requestToggleBot()")
        except Exception:
            pass

    def _reconnect(_icon=None, _item=None):
        try:
            res = bridge.reconnect_now("")
            if not res.get("ok") and res.get("need_pin"):
                window.show()
                bridge._set_tray_window_hidden(False)
                window.evaluate_js("window.__requestReconnect && window.__requestReconnect()")
        except Exception:
            pass

    def _quit(_icon=None, _item=None):
        try:
            res = bridge.request_close("")
            if not res.get("ok"):
                # Locked: show window so user can enter PIN via existing flow.
                try:
                    window.show()
                    bridge._set_tray_window_hidden(False)
                except Exception:
                    pass
                try:
                    window.evaluate_js("window.__openClosePinModal && window.__openClosePinModal()")
                except Exception:
                    pass
        except Exception:
            try:
                bridge.shutdown()
                window.destroy()
            except Exception:
                pass

    def _toggle_bot_label(_item):
        return "Tắt tự động kết nối" if bridge.controller.is_running else "Bật tự động kết nối"

    def _window_label(_item):
        return "Hiện cửa sổ" if bridge._tray_window_hidden else "Ẩn cửa sổ"

    menu = pystray.Menu(
        pystray.MenuItem("Mở AWING Auto-Connect", _show, default=True),
        pystray.MenuItem(_window_label, _toggle_window),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(_toggle_bot_label, _toggle_bot),
        pystray.MenuItem("Kết nối lại ngay", _reconnect),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Thoát ứng dụng", _quit),
    )
    icon = pystray.Icon("AWINGAutoConnect", image, "AWING Auto-Connect", menu)

    def _run():
        try:
            icon.run()
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True, name="AWINGTray").start()
    return icon


def run_web_ui(auto_start_bot: bool = False, start_hidden: bool = False) -> int:
    """Launch the Liquid Glass pywebview desktop window."""
    import webview  # Imported lazily

    bridge = WebUIBridge(auto_start_bot=auto_start_bot)
    title = WINDOW_TITLE
    icon_path = get_icon_path()
    dark = bridge.cfg.get("theme") == "dark"

    window = webview.create_window(
        title=title,
        html=LIQUID_GLASS_HTML,
        js_api=bridge,
        width=480,
        height=820,
        min_size=(440, 720),
        resizable=True,
        background_color="#0F1620" if dark else "#FAFAFB",
        hidden=bool(start_hidden),
    )
    if window is None:
        raise RuntimeError("pywebview failed to create window")
    bridge.attach_window(window)

    tray_icon: dict[str, Any] = {"icon": None}

    def _on_closing():
        if (
            tray_icon["icon"] is not None
            and bridge.cfg.get("close_to_tray", True)
            and not getattr(bridge, "_allow_close", False)
        ):
            try:
                window.hide()
                bridge._set_tray_window_hidden(True)
            except Exception:
                pass
            return False
        return bridge.on_closing()

    window.events.closing += _on_closing

    window.events.restored += bridge._on_window_restored
    bridge._set_tray_window_hidden(bool(start_hidden))
    if start_hidden:
        # The page loads after this call; re-send the state so a hidden start doesn't poll.
        window.events.loaded += lambda: bridge._suspend_webview(True)

    def _on_started() -> None:
        # Apply Windows 11 dark titlebar + custom Wi-Fi shield icon once window exists
        for _ in range(25):
            hwnd = _find_window_hwnd(title)
            if hwnd:
                _apply_win32_chrome(hwnd, icon_path, dark)
                break
            threading.Event().wait(0.08)
        tray_icon["icon"] = _start_tray(bridge, window, icon_path)
        bridge._set_tray_icon(tray_icon["icon"])
        # If tray isn't available but start_hidden was requested, show window.
        if start_hidden and tray_icon["icon"] is None:
            try:
                window.show()
            except Exception:
                pass
        if auto_start_bot:
            bridge.controller.start()
            bridge._refresh_tray_menu()

    try:
        webview.start(
            _on_started,
            gui="edgechromium",
            icon=str(icon_path) if icon_path else None,
        )
        return 0
    finally:
        try:
            icon = tray_icon.get("icon")
            if icon is not None:
                icon.stop()
        except Exception:
            pass
        bridge.shutdown()
