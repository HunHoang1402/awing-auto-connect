"""AWING Auto-Connect Liquid Glass Desktop UI powered by pywebview (Edge WebView2)."""

from __future__ import annotations

import collections
import ctypes
import os
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app.about import get_about_details
from app.core import BotConfig, BotController
from app.portal import read_session_remaining_seconds
from app.security import (
    ALLOWED_CHECK_HOSTS,
    ALLOWED_PORTAL_HOSTS,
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


def _apply_win32_chrome(hwnd: int, icon_path: Path | None) -> None:
    """Apply Windows 11 dark titlebar and custom window icon to a native HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        value = ctypes.c_int(1)
        res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)
        )
        if res != 0:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 19, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass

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
        self._allow_close = False
        self._auto_start_bot = auto_start_bot

        self.cfg: dict[str, Any] = self._safe_load_config()
        if not isinstance(self.cfg.get("close_to_tray", True), bool):
            self.cfg["close_to_tray"] = True
        self.locked: bool = bool(self.cfg.get("locked", False) and self._has_pin())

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
                self.controller.start()
                self._refresh_tray_menu()
                return {"ok": True, "state": self.get_state()}

    def reconnect_now(self) -> dict[str, Any]:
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
                return {"ok": False, "error": "Chu kỳ kiểm tra phải từ 5 đến 3600 giây."}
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
# Self-Contained Liquid Glass HTML / CSS / JS (Zero external CDNs — 100% offline)
# ---------------------------------------------------------------------------
LIQUID_GLASS_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AWING Auto-Connect</title>
<style>
  :root {
    --bg-base: #060B18;
    --glass-bg: rgba(255, 255, 255, 0.068);
    --glass-bg-hover: rgba(255, 255, 255, 0.11);
    --glass-bg-strong: rgba(16, 26, 48, 0.72);
    --glass-border: rgba(255, 255, 255, 0.15);
    --glass-border-strong: rgba(255, 255, 255, 0.24);
    --glass-specular: inset 0 1px 0 rgba(255, 255, 255, 0.24);
    --text-primary: #F8FAFC;
    --text-secondary: #CBD5E1;
    --text-muted: #94A3B8;
    --emerald: #22C55E;
    --emerald-glow: rgba(34, 197, 94, 0.45);
    --cyan: #38BDF8;
    --amber: #F59E0B;
    --red: #EF4444;
    --font-ui: "Segoe UI Variable Display", "Segoe UI Variable Text", "Segoe UI", system-ui, -apple-system, sans-serif;
    --font-mono: "Cascadia Mono", "Consolas", monospace;
  }

  * {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
    user-select: none;
    -webkit-font-smoothing: antialiased;
  }

  html, body {
    width: 100%;
    height: 100%;
    overflow: hidden;
    background: var(--bg-base);
    color: var(--text-primary);
    font-family: var(--font-ui);
  }

  /* Ambient Liquid Mesh Orbs */
  .ambient-bg {
    position: fixed;
    inset: 0;
    overflow: hidden;
    z-index: 0;
    background: radial-gradient(circle at 50% 0%, #0E1C38 0%, #060B18 72%);
  }

  .orb {
    position: absolute;
    border-radius: 50%;
    filter: blur(72px);
    opacity: 0.58;
    transition: background 0.8s ease, opacity 0.8s ease;
    will-change: transform;
  }

  .orb-1 {
    width: 260px;
    height: 260px;
    top: -70px;
    left: -60px;
    background: radial-gradient(circle, #0EA5E9 0%, rgba(14, 165, 233, 0) 70%);
    animation: floatOrb1 14s ease-in-out infinite alternate;
  }

  .orb-2 {
    width: 280px;
    height: 280px;
    top: 180px;
    right: -90px;
    background: radial-gradient(circle, #10B981 0%, rgba(16, 185, 129, 0) 70%);
    opacity: 0.36;
    animation: floatOrb2 16s ease-in-out infinite alternate;
  }

  .orb-3 {
    width: 260px;
    height: 260px;
    bottom: -90px;
    left: 40px;
    background: radial-gradient(circle, #6366F1 0%, rgba(99, 102, 241, 0) 70%);
    opacity: 0.42;
    animation: floatOrb3 18s ease-in-out infinite alternate;
  }

  body.state-connected .orb-2,
  body.state-watching .orb-2 {
    opacity: 0.65;
  }

  @keyframes floatOrb1 {
    from { transform: translate(0, 0) scale(1); }
    to { transform: translate(28px, 22px) scale(1.08); }
  }
  @keyframes floatOrb2 {
    from { transform: translate(0, 0) scale(1); }
    to { transform: translate(-24px, -28px) scale(1.06); }
  }
  @keyframes floatOrb3 {
    from { transform: translate(0, 0) scale(1); }
    to { transform: translate(22px, -18px) scale(1.07); }
  }

  /* App Shell */
  .shell {
    position: relative;
    z-index: 1;
    display: flex;
    flex-direction: column;
    height: 100%;
    padding: 16px 18px 16px;
    gap: 12px;
  }

  /* Glass Surface Utility */
  .glass {
    background: var(--glass-bg);
    backdrop-filter: blur(24px) saturate(180%);
    -webkit-backdrop-filter: blur(24px) saturate(180%);
    border: 1px solid var(--glass-border);
    box-shadow: var(--glass-specular), 0 14px 34px rgba(0, 0, 0, 0.36);
  }

  /* Header */
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-shrink: 0;
  }

  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  .brand-icon {
    width: 36px;
    height: 36px;
    border-radius: 12px;
    display: grid;
    place-items: center;
    background: linear-gradient(145deg, rgba(56, 189, 248, 0.22), rgba(34, 197, 94, 0.14));
    border: 1px solid rgba(255, 255, 255, 0.2);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 6px 16px rgba(0, 0, 0, 0.32);
  }

  .brand-title {
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.01em;
    line-height: 1.15;
  }

  .brand-sub {
    font-size: 11px;
    color: var(--text-muted);
    margin-top: 1px;
  }

  .lock-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 11px;
    border-radius: 999px;
    font-size: 11.5px;
    font-weight: 600;
    color: var(--text-secondary);
    cursor: pointer;
    transition: all 0.2s ease;
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.16);
    box-shadow: var(--glass-specular);
    backdrop-filter: blur(16px);
  }

  .lock-pill:hover {
    background: rgba(255, 255, 255, 0.14);
  }

  .lock-pill.locked {
    background: rgba(245, 158, 11, 0.18);
    border-color: rgba(245, 158, 11, 0.48);
    color: #FDE68A;
  }

  /* Main Tab Views */
  .views {
    flex: 1;
    min-height: 0;
    position: relative;
  }

  .view {
    display: none;
    flex-direction: column;
    height: 100%;
    gap: 12px;
    animation: fadeSlide 0.22s ease;
  }

  .view.active {
    display: flex;
  }

  @keyframes fadeSlide {
    from { opacity: 0; transform: translateY(6px); }
    to { opacity: 1; transform: translateY(0); }
  }

  /* Tab 1: Compact VPN 1-Tap Hero */
  .hero-stage {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 14px;
    padding: 6px 0;
  }

  .status-pill {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 6px 15px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.04em;
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.16);
    box-shadow: var(--glass-specular);
    backdrop-filter: blur(18px);
    color: var(--text-secondary);
    transition: all 0.3s ease;
  }

  .status-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #64748B;
    box-shadow: 0 0 8px rgba(100, 116, 139, 0.6);
    transition: all 0.3s ease;
  }

  .status-pill.s-watching {
    background: rgba(56, 189, 248, 0.16);
    border-color: rgba(56, 189, 248, 0.45);
    color: #BAE6FD;
  }
  .status-pill.s-watching .status-dot {
    background: #38BDF8;
    box-shadow: 0 0 12px #38BDF8;
  }

  .status-pill.s-connected {
    background: rgba(34, 197, 94, 0.16);
    border-color: rgba(34, 197, 94, 0.48);
    color: #BBF7D0;
  }
  .status-pill.s-connected .status-dot {
    background: #22C55E;
    box-shadow: 0 0 12px #22C55E;
  }

  .status-pill.s-reconnecting {
    background: rgba(245, 158, 11, 0.18);
    border-color: rgba(245, 158, 11, 0.48);
    color: #FDE68A;
  }
  .status-pill.s-reconnecting .status-dot {
    background: #F59E0B;
    box-shadow: 0 0 12px #F59E0B;
    animation: pulseDot 1s infinite;
  }

  .status-pill.s-error {
    background: rgba(239, 68, 68, 0.18);
    border-color: rgba(239, 68, 68, 0.5);
    color: #FECACA;
  }
  .status-pill.s-error .status-dot {
    background: #EF4444;
    box-shadow: 0 0 12px #EF4444;
  }

  @keyframes pulseDot {
    0%, 100% { transform: scale(1); opacity: 1; }
    50% { transform: scale(1.35); opacity: 0.65; }
  }

  /* Centerpiece Circular Liquid Glass Power Button */
  .power-wrap {
    position: relative;
    width: 174px;
    height: 174px;
    display: grid;
    place-items: center;
  }

  .power-halo {
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 1.5px solid rgba(255, 255, 255, 0.13);
    background: radial-gradient(circle, rgba(56, 189, 248, 0.12) 0%, rgba(56, 189, 248, 0) 68%);
    transition: all 0.45s ease;
  }

  .power-btn {
    position: relative;
    width: 144px;
    height: 144px;
    border-radius: 50%;
    border: 1.5px solid rgba(255, 255, 255, 0.24);
    background: linear-gradient(155deg, rgba(255, 255, 255, 0.15) 0%, rgba(255, 255, 255, 0.04) 55%, rgba(15, 23, 42, 0.35) 100%);
    backdrop-filter: blur(26px) saturate(190%);
    -webkit-backdrop-filter: blur(26px) saturate(190%);
    box-shadow:
      inset 0 2px 1px rgba(255, 255, 255, 0.36),
      inset 0 -8px 18px rgba(0, 0, 0, 0.32),
      0 18px 40px rgba(0, 0, 0, 0.45);
    color: var(--text-primary);
    cursor: pointer;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.35s ease, border-color 0.35s ease, background 0.35s ease;
    outline: none;
  }

  .power-btn:hover {
    transform: scale(1.035);
    border-color: rgba(255, 255, 255, 0.38);
  }

  .power-btn:active {
    transform: scale(0.965);
  }

  .power-btn:focus-visible {
    box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.6), inset 0 2px 1px rgba(255, 255, 255, 0.36);
  }

  .power-btn svg {
    width: 40px;
    height: 40px;
    transition: color 0.3s ease, filter 0.3s ease;
  }

  .power-label {
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
  }

  /* Power ON / Connected luminous emerald halo */
  .power-wrap.is-on .power-halo {
    border-color: rgba(34, 197, 94, 0.52);
    background: radial-gradient(circle, rgba(34, 197, 94, 0.34) 0%, rgba(34, 197, 94, 0) 70%);
    box-shadow: 0 0 42px rgba(34, 197, 94, 0.34);
    animation: breatheHalo 3s ease-in-out infinite;
  }

  .power-wrap.is-on .power-btn {
    border-color: rgba(74, 222, 128, 0.65);
    background: linear-gradient(155deg, rgba(34, 197, 94, 0.36) 0%, rgba(16, 185, 129, 0.16) 58%, rgba(6, 78, 59, 0.42) 100%);
    box-shadow:
      inset 0 2px 2px rgba(187, 247, 208, 0.48),
      inset 0 -8px 20px rgba(5, 46, 22, 0.45),
      0 18px 44px rgba(34, 197, 94, 0.32);
  }

  .power-wrap.is-on .power-btn svg {
    color: #86EFAC;
    filter: drop-shadow(0 0 10px rgba(74, 222, 128, 0.7));
  }

  .power-wrap.is-reconnecting .power-halo {
    border-color: rgba(245, 158, 11, 0.55);
    background: radial-gradient(circle, rgba(245, 158, 11, 0.32) 0%, rgba(245, 158, 11, 0) 70%);
  }

  .power-wrap.is-reconnecting .power-btn {
    border-color: rgba(251, 191, 36, 0.6);
    background: linear-gradient(155deg, rgba(245, 158, 11, 0.32) 0%, rgba(180, 83, 9, 0.18) 100%);
  }

  @keyframes breatheHalo {
    0%, 100% { transform: scale(1); opacity: 0.9; }
    50% { transform: scale(1.055); opacity: 1; }
  }

  .status-desc {
    font-size: 12.5px;
    color: var(--text-secondary);
    text-align: center;
    max-width: 310px;
    line-height: 1.4;
  }

  .countdown {
    min-height: 16px;
    margin-top: -2px;
    color: #FCD34D;
    font-size: 12px;
    font-weight: 650;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }

  /* Glass Stats Card */
  .stats-card {
    border-radius: 18px;
    padding: 13px 16px;
    display: grid;
    grid-template-columns: 1fr 1px 1fr;
    align-items: center;
    gap: 12px;
    flex-shrink: 0;
  }

  .session-card {
    border-radius: 15px;
    padding: 10px 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-shrink: 0;
  }

  .session-label {
    color: var(--text-muted);
    font-size: 11px;
    font-weight: 650;
    letter-spacing: 0.03em;
  }

  .session-value {
    color: #4ADE80;
    font-size: 20px;
    font-weight: 750;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }

  .stat-divider {
    width: 1px;
    height: 30px;
    background: rgba(255, 255, 255, 0.12);
  }

  .stat-item {
    display: flex;
    flex-direction: column;
    gap: 3px;
  }

  .stat-label {
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--text-muted);
  }

  .stat-value {
    font-size: 14px;
    font-weight: 700;
    color: var(--text-primary);
  }

  /* Action Buttons Row */
  .actions-row {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
    flex-shrink: 0;
  }

  .glass-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    height: 42px;
    padding: 0 14px;
    border-radius: 14px;
    font-family: var(--font-ui);
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-primary);
    background: var(--glass-bg);
    backdrop-filter: blur(20px) saturate(170%);
    border: 1px solid var(--glass-border);
    box-shadow: var(--glass-specular), 0 8px 20px rgba(0, 0, 0, 0.25);
    cursor: pointer;
    transition: all 0.18s ease;
    outline: none;
  }

  .glass-btn:hover:not(:disabled) {
    background: var(--glass-bg-hover);
    border-color: var(--glass-border-strong);
    transform: translateY(-1px);
  }

  .glass-btn:active:not(:disabled) {
    transform: translateY(0);
  }

  .glass-btn:disabled {
    opacity: 0.55;
    cursor: default;
  }

  .glass-btn.primary {
    background: linear-gradient(135deg, rgba(37, 99, 235, 0.65), rgba(14, 165, 233, 0.55));
    border-color: rgba(125, 211, 252, 0.45);
  }
  .glass-btn.primary:hover:not(:disabled) {
    background: linear-gradient(135deg, rgba(59, 130, 246, 0.78), rgba(56, 189, 248, 0.68));
  }

  .glass-btn.amber {
    background: linear-gradient(135deg, rgba(245, 158, 11, 0.72), rgba(217, 119, 6, 0.62));
    border-color: rgba(253, 230, 138, 0.45);
    color: #0F172A;
    font-weight: 700;
  }
  .glass-btn.amber:hover:not(:disabled) {
    background: linear-gradient(135deg, rgba(251, 191, 36, 0.85), rgba(245, 158, 11, 0.78));
  }

  .glass-btn.sm {
    height: 32px;
    padding: 0 11px;
    border-radius: 10px;
    font-size: 11.5px;
  }

  /* Tab 2: Security & Settings */
  .section-card {
    border-radius: 18px;
    padding: 15px 16px;
    display: flex;
    flex-direction: column;
    gap: 11px;
  }

  .section-title {
    font-size: 13px;
    font-weight: 700;
    color: var(--text-primary);
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .pin-status-tag {
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    padding: 2px 9px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.12);
  }
  .pin-status-tag.is-set {
    color: #86EFAC;
    background: rgba(34, 197, 94, 0.14);
    border-color: rgba(34, 197, 94, 0.35);
  }

  .sec-btns {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 9px;
  }

  .helper-note {
    font-size: 11px;
    color: var(--text-muted);
    line-height: 1.38;
  }

  .setting-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }

  .setting-label {
    font-size: 12.5px;
    color: var(--text-secondary);
  }

  /* Glass Numeric Stepper */
  .stepper {
    display: inline-flex;
    align-items: center;
    border-radius: 11px;
    background: rgba(6, 11, 24, 0.65);
    border: 1px solid rgba(255, 255, 255, 0.15);
    overflow: hidden;
  }

  .stepper button {
    width: 30px;
    height: 30px;
    border: none;
    background: rgba(255, 255, 255, 0.06);
    color: var(--text-primary);
    font-size: 15px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s ease;
  }

  .stepper button:hover {
    background: rgba(255, 255, 255, 0.15);
  }

  .stepper input {
    width: 48px;
    height: 30px;
    border: none;
    background: transparent;
    color: var(--text-primary);
    text-align: center;
    font-family: var(--font-ui);
    font-size: 12.5px;
    font-weight: 700;
    outline: none;
    user-select: text;
  }

  .stepper .unit {
    font-size: 11px;
    color: var(--text-muted);
    padding-right: 6px;
  }

  /* Glass Switch */
  .switch {
    position: relative;
    width: 44px;
    height: 24px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(255, 255, 255, 0.2);
    cursor: pointer;
    transition: all 0.22s ease;
    flex-shrink: 0;
  }

  .switch::after {
    content: "";
    position: absolute;
    top: 2px;
    left: 2px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: #F8FAFC;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
    transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1);
  }

  .switch.on {
    background: rgba(34, 197, 94, 0.78);
    border-color: rgba(134, 239, 172, 0.6);
  }

  .switch.on::after {
    transform: translateX(20px);
  }

  /* Tab 3: Live Redacted Log Console */
  .log-card {
    flex: 1;
    min-height: 0;
    border-radius: 18px;
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }

  .log-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }

  .log-actions {
    display: flex;
    gap: 7px;
  }

  .log-console {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    border-radius: 12px;
    background: rgba(4, 8, 18, 0.74);
    border: 1px solid rgba(255, 255, 255, 0.09);
    padding: 10px 12px;
    font-family: var(--font-mono);
    font-size: 11.5px;
    line-height: 1.55;
    user-select: text;
  }

  .log-console::-webkit-scrollbar {
    width: 6px;
  }
  .log-console::-webkit-scrollbar-track {
    background: transparent;
  }
  .log-console::-webkit-scrollbar-thumb {
    background: rgba(255, 255, 255, 0.16);
    border-radius: 999px;
  }

  .log-line {
    word-break: break-word;
    margin-bottom: 3px;
  }
  .log-ts { color: #64748B; }
  .log-ok { color: #4ADE80; }
  .log-warn { color: #FBBF24; }
  .log-err { color: #F87171; }
  .log-info { color: #E2E8F0; }

  /* Bottom Liquid Glass Tab Dock */
  .tab-dock {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 4px;
    padding: 5px;
    border-radius: 18px;
    flex-shrink: 0;
  }

  .tab-btn {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    height: 46px;
    border: 1px solid transparent;
    border-radius: 13px;
    background: transparent;
    color: var(--text-muted);
    font-family: var(--font-ui);
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.2s ease;
  }

  .tab-btn:hover {
    color: var(--text-primary);
  }

  .tab-btn.active {
    background: rgba(255, 255, 255, 0.13);
    border-color: rgba(255, 255, 255, 0.2);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25);
    color: var(--text-primary);
  }

  /* Glass Modals */
  .modal-backdrop {
    position: fixed;
    inset: 0;
    z-index: 30;
    display: none;
    align-items: center;
    justify-content: center;
    padding: 20px;
    background: rgba(4, 8, 18, 0.68);
    backdrop-filter: blur(10px);
  }

  .modal-backdrop.open {
    display: flex;
  }

  .modal-card {
    width: 100%;
    max-width: 330px;
    border-radius: 20px;
    padding: 20px;
    background: rgba(16, 26, 48, 0.88);
    backdrop-filter: blur(28px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.2);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 24px 50px rgba(0, 0, 0, 0.6);
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  #aboutModal .modal-card {
    max-width: 420px;
  }

  .modal-title {
    font-size: 15px;
    font-weight: 700;
  }

  .modal-sub {
    font-size: 12px;
    color: var(--text-secondary);
    line-height: 1.4;
  }

  .field-group {
    display: flex;
    flex-direction: column;
    gap: 5px;
  }

  .field-group label {
    font-size: 11.5px;
    color: var(--text-secondary);
  }

  .glass-input {
    width: 100%;
    height: 38px;
    padding: 0 12px;
    border-radius: 11px;
    background: rgba(6, 11, 24, 0.72);
    border: 1px solid rgba(255, 255, 255, 0.16);
    color: var(--text-primary);
    font-family: var(--font-ui);
    font-size: 13.5px;
    outline: none;
    user-select: text;
    transition: border-color 0.15s ease;
  }

  .glass-input:focus {
    border-color: var(--cyan);
  }

  .modal-error {
    font-size: 11.5px;
    color: #FCA5A5;
    min-height: 15px;
  }

  .modal-actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }

  /* Toast */
  .toast {
    position: fixed;
    top: 14px;
    left: 50%;
    transform: translateX(-50%) translateY(-16px);
    z-index: 40;
    padding: 8px 14px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: rgba(15, 23, 42, 0.9);
    border: 1px solid rgba(255, 255, 255, 0.2);
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.5);
    backdrop-filter: blur(18px);
    opacity: 0;
    pointer-events: none;
    transition: all 0.25s ease;
    white-space: nowrap;
  }
  .toast.show {
    opacity: 1;
    transform: translateX(-50%) translateY(0);
  }
</style>
</head>
<body>
  <div class="ambient-bg">
    <div class="orb orb-1"></div>
    <div class="orb orb-2"></div>
    <div class="orb orb-3"></div>
  </div>

  <div class="toast" id="toast"></div>

  <div class="shell">
    <!-- Top Header -->
    <header class="header">
      <div class="brand">
        <div class="brand-icon" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
            <path d="M12 2.5L4.5 5.6V11.2C4.5 16.2 7.7 20.4 12 21.8C16.3 20.4 19.5 16.2 19.5 11.2V5.6L12 2.5Z" stroke="#38BDF8" stroke-width="1.8" stroke-linejoin="round"/>
            <path d="M8.5 11.6C10.4 9.8 13.6 9.8 15.5 11.6" stroke="#4ADE80" stroke-width="1.8" stroke-linecap="round"/>
            <path d="M10.2 13.8C11.2 12.9 12.8 12.9 13.8 13.8" stroke="#4ADE80" stroke-width="1.8" stroke-linecap="round"/>
            <circle cx="12" cy="16.2" r="1.2" fill="#4ADE80"/>
          </svg>
        </div>
        <div>
          <div class="brand-title">AWING Auto-Connect</div>
          <div class="brand-sub">Giữ kết nối Wi-Fi tự động</div>
        </div>
      </div>

      <button class="lock-pill" id="headerLockPill" title="Khóa / Mở khóa điều khiển">
        <svg id="headerLockIcon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <rect x="4" y="11" width="16" height="10" rx="2"/>
          <path d="M8 11V7a4 4 0 0 1 7.6-1.7"/>
        </svg>
        <span id="headerLockText">Chưa khóa</span>
      </button>
    </header>

    <!-- Views -->
    <main class="views">
      <!-- TAB 1: KẾT NỐI -->
      <section class="view active" id="tab-connect">
        <div class="hero-stage">
          <div class="status-pill" id="statusPill">
            <span class="status-dot"></span>
            <span id="statusText">ĐÃ TẮT</span>
          </div>

          <div class="power-wrap" id="powerWrap">
            <div class="power-halo"></div>
            <button class="power-btn" id="powerBtn" aria-label="Bật hoặc tắt tự động kết nối">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
                <path d="M12 2.8v8.4"/>
                <path d="M6.6 5.8a8 8 0 1 0 10.8 0"/>
              </svg>
              <span class="power-label" id="powerLabel">BẬT</span>
            </button>
          </div>

          <div class="status-desc" id="statusDesc">
            Chạm để bật tự động duy trì kết nối Wi-Fi AWING.
          </div>
          <div class="countdown" id="countdown" aria-live="polite"></div>
        </div>

        <div class="glass stats-card">
          <div class="stat-item">
            <span class="stat-label">Lần kiểm tra cuối</span>
            <span class="stat-value" id="statLastCheck">Chưa kiểm tra</span>
          </div>
          <div class="stat-divider"></div>
          <div class="stat-item">
            <span class="stat-label">Số lần kết nối lại</span>
            <span class="stat-value" id="statReconnects">0</span>
          </div>
        </div>

        <div class="glass session-card" aria-live="polite">
          <span class="session-label">Thời hạn phiên Wi-Fi còn</span>
          <strong class="session-value" id="sessionRemaining">--:--</strong>
        </div>

        <div class="actions-row">
          <button class="glass-btn primary" id="reconnectBtn">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M21 12a9 9 0 1 1-2.64-6.36"/>
              <polyline points="21 3 21 9 15 9"/>
            </svg>
            <span>Kết nối ngay</span>
          </button>
          <button class="glass-btn" id="checkNetBtn">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="12" r="9"/>
              <path d="M3.6 9h16.8M3.6 15h16.8M12 3a13 13 0 0 0 0 18M12 3a13 13 0 0 1 0 18"/>
            </svg>
            <span id="checkNetLabel">Kiểm tra mạng</span>
          </button>
        </div>
        <button class="glass-btn" id="mainUpdateBtn" style="width:100%;display:none">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M12 3v12m0 0-4-4m4 4 4-4M5 21h14"/>
          </svg>
          <span id="mainUpdateLabel">Update</span>
        </button>
      </section>

      <!-- TAB 2: BẢO MẬT & CÀI ĐẶT -->
      <section class="view" id="tab-settings">
        <div class="glass section-card">
          <div class="section-title">
            <span>Bảo mật mã PIN</span>
            <span class="pin-status-tag" id="pinStatusTag">Chưa thiết lập</span>
          </div>
          <div class="sec-btns">
            <button class="glass-btn" id="setPinBtn">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <circle cx="7.5" cy="15.5" r="4.5"/>
                <path d="m21 2-9.6 9.6M15.5 7.5 19 11"/>
              </svg>
              <span>Đặt / Đổi PIN</span>
            </button>
            <button class="glass-btn amber" id="toggleLockBtn">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                <rect x="4" y="11" width="16" height="10" rx="2"/>
                <path d="M8 11V7a4 4 0 0 1 8 0v4"/>
              </svg>
              <span id="toggleLockLabel">Khóa điều khiển</span>
            </button>
          </div>
        </div>

        <div class="glass section-card">
          <div class="section-title">
            <span>Cài đặt kết nối</span>
          </div>

          <div class="setting-row">
            <span class="setting-label">Chu kỳ kiểm tra</span>
            <div class="stepper">
              <button type="button" id="ceMinus">−</button>
              <input type="number" id="checkEveryInput" min="5" max="3600" value="30">
              <span class="unit">s</span>
              <button type="button" id="cePlus">+</button>
            </div>
          </div>

          <div class="setting-row">
            <span class="setting-label">Chờ trước khi bấm</span>
            <div class="stepper">
              <button type="button" id="wbMinus">−</button>
              <input type="number" id="waitBeforeInput" min="0" max="60" value="0">
              <span class="unit">s</span>
              <button type="button" id="wbPlus">+</button>
            </div>
          </div>

          <div class="setting-row">
            <span class="setting-label">Tự khởi động cùng Windows</span>
            <div class="switch" id="autostartSwitch" role="switch" aria-checked="false" tabindex="0"></div>
          </div>

          <div class="setting-row">
            <span class="setting-label">Thu nhỏ xuống khay khi đóng</span>
            <div class="switch on" id="closeToTraySwitch" role="switch" aria-checked="true" tabindex="0"></div>
          </div>

          <div class="setting-row">
            <span class="setting-label">Đăng nhập HTTP (không mở Edge)</span>
            <div class="switch on" id="fastLoginSwitch" role="switch" aria-checked="true" tabindex="0"></div>
          </div>

        </div>

        <div class="glass section-card">
          <div class="section-title">
            <span>Cập nhật ứng dụng</span>
          </div>
          <div class="helper-note" id="updateStatus" role="status" aria-live="polite">
            Đang kiểm tra phiên bản...
          </div>
          <div class="sec-btns">
            <button class="glass-btn" id="checkUpdateBtn">Kiểm tra cập nhật</button>
            <button class="glass-btn primary" id="restartUpdateBtn" style="display:none">Restart to Update</button>
          </div>
        </div>
        <div class="glass section-card">
        <div class="section-title"><span>Thông tin ứng dụng</span></div>
        <div class="helper-note">Xem phiên bản hiện tại và thông tin môi trường.</div>
        <div class="sec-btns"><button class="glass-btn" id="aboutBtn">Giới thiệu (About)</button></div>
        </div>
      </section>

      <!-- TAB 3: NHẬT KÝ -->
      <section class="view" id="tab-logs">
        <div class="glass log-card">
          <div class="log-header">
            <span class="section-title">Nhật ký hoạt động</span>
            <div class="log-actions">
              <button class="glass-btn sm" id="clearLogsBtn">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="3 6 5 6 21 6"/>
                  <path d="M8 6V4h8v2M6 6l1 14h10l1-14"/>
                </svg>
                <span>Xóa</span>
              </button>
              <button class="glass-btn sm" id="openFolderBtn">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>
                </svg>
                <span>Thư mục</span>
              </button>
            </div>
          </div>
          <div class="log-console" id="logConsole"></div>
        </div>
      </section>
    </main>

    <!-- Bottom Glass Tab Dock -->
    <nav class="glass tab-dock" aria-label="Điều hướng">
      <button class="tab-btn active" data-tab="connect">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M5 12.55a11 11 0 0 1 14.08 0"/>
          <path d="M8.53 16.11a6 6 0 0 1 6.95 0"/>
          <circle cx="12" cy="19.5" r="1"/>
        </svg>
        <span>Kết nối</span>
      </button>
      <button class="tab-btn" data-tab="settings">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 2.5L4.5 5.6V11.2C4.5 16.2 7.7 20.4 12 21.8C16.3 20.4 19.5 16.2 19.5 11.2V5.6L12 2.5Z"/>
        </svg>
        <span>Bảo mật</span>
      </button>
      <button class="tab-btn" data-tab="logs">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <polyline points="4 17 10 11 4 5"/>
          <line x1="12" y1="19" x2="20" y2="19"/>
        </svg>
        <span>Nhật ký</span>
      </button>
    </nav>
  </div>

  <!-- PIN Verify Modal -->
  <div class="modal-backdrop" id="pinVerifyModal">
    <div class="modal-card">
      <div class="modal-title">Xác thực mã PIN</div>
      <div class="modal-sub" id="pinVerifyPrompt">Nhập mã PIN để tiếp tục:</div>
      <div class="field-group">
        <input class="glass-input" type="password" id="pinVerifyInput" placeholder="Nhập mã PIN...">
      </div>
      <div class="modal-error" id="pinVerifyError"></div>
      <div class="modal-actions">
        <button class="glass-btn sm" id="pinVerifyCancel">Hủy</button>
        <button class="glass-btn sm primary" id="pinVerifySubmit">Xác nhận</button>
      </div>
    </div>
  </div>

  <!-- Set / Change PIN Modal -->
  <div class="modal-backdrop" id="setPinModal">
    <div class="modal-card">
      <div class="modal-title" id="setPinTitle">Đặt mã PIN bảo vệ</div>
  <div class="modal-sub">Mã PIN cần ít nhất 4 ký tự.</div>
      <div class="field-group" id="curPinGroup" style="display:none">
        <label for="curPinInput">Mã PIN hiện tại</label>
        <input class="glass-input" type="password" id="curPinInput" placeholder="••••">
      </div>
      <div class="field-group">
        <label for="newPinInput">Mã PIN mới</label>
        <input class="glass-input" type="password" id="newPinInput" placeholder="Tối thiểu 4 ký tự">
      </div>
      <div class="field-group">
        <label for="confirmPinInput">Nhập lại mã PIN mới</label>
        <input class="glass-input" type="password" id="confirmPinInput" placeholder="Nhập lại mã PIN">
      </div>
      <div class="modal-error" id="setPinError"></div>
      <div class="modal-actions">
        <button class="glass-btn sm" id="setPinCancel">Hủy</button>
        <button class="glass-btn sm primary" id="setPinSubmit">Lưu mã PIN</button>
      </div>
    </div>
  </div>

  <div class="modal-backdrop" id="aboutModal" role="dialog" aria-modal="true" aria-labelledby="aboutTitle">
    <div class="modal-card">
      <div class="modal-title" id="aboutTitle">AWING Auto-Connect</div>
      <div class="modal-sub" id="aboutDetails" style="white-space:pre-line;font-family:var(--font-mono)"></div>
      <div class="modal-actions">
        <button class="glass-btn sm" id="aboutCloseBtn">Đóng</button>
        <button class="glass-btn sm primary" id="aboutCopyBtn">Sao chép</button>
      </div>
    </div>
  </div>

<script>
  const STATUS_COPY = {
    STOPPED:      { label: "ĐÃ TẮT",                  cls: "",               desc: "Chạm để bật tự động duy trì kết nối Wi-Fi AWING." },
    WATCHING:     { label: "ĐANG BẬT",                cls: "s-watching",     desc: "Đang theo dõi trạng thái kết nối Internet định kỳ." },
    CONNECTED:    { label: "ĐANG BẬT · ĐÃ KẾT NỐI",   cls: "s-connected",    desc: "Kết nối Internet hoạt động ổn định." },
    RECONNECTING: { label: "ĐANG KẾT NỐI LẠI",        cls: "s-reconnecting", desc: "Đang tự động đăng nhập lại cổng Wi-Fi AWING..." },
    ERROR:        { label: "LỖI",                     cls: "s-error",        desc: "Gặp sự cố khi kết nối. Xem chi tiết ở tab Nhật ký." },
  };

  let appState = {
    status: "STOPPED",
    is_running: false,
    last_check: "Chưa kiểm tra",
    reconnect_count: 0,
    locked: false,
    has_pin: false,
    check_every: 30,
    wait_before_click: 0,
    autostart: false,
    close_to_tray: true,
    logs: [],
  };
  let settingsDirty = false;
  let settingsSaveTimer = null;
  let settingsSavePending = false;
  let settingsSaveInProgress = false;
  let lastLogCount = -1;
  let pinModalHandler = null;
  let toastTimer = null;

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function switchTab(name) {
    document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    document.getElementById("tab-" + name).classList.add("active");
    document.querySelector(`.tab-btn[data-tab="${name}"]`).classList.add("active");
  }

  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function formatMinutesSeconds(totalSeconds) {
    const value = Math.max(0, Number(totalSeconds) || 0);
    const minutes = Math.floor(value / 60);
    const seconds = Math.floor(value % 60);
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function renderState(s) {
    appState = s;
    const key = (s.status || "STOPPED").toUpperCase();
    const meta = STATUS_COPY[key] || STATUS_COPY.STOPPED;

    // Body ambient tint
    document.body.className = "state-" + key.toLowerCase();

    // Status pill & desc
    const pill = document.getElementById("statusPill");
    pill.className = "status-pill " + meta.cls;
    document.getElementById("statusText").textContent = meta.label;
    const descEl = document.getElementById("statusDesc");
    const sessLeft = s.portal_session_remaining_seconds;
    const idleLowSession = !s.is_running && s.portal_session_status === "active" && sessLeft > 0 && sessLeft < 120;
    descEl.textContent = idleLowSession ? "Tự động kết nối đang TẮT, phiên sắp hết. Bấm BẬT để giữ mạng." : meta.desc;
    descEl.style.color = idleLowSession ? "var(--amber)" : "";

    const remaining = Number(s.remaining_seconds || 0);
    const countdown = document.getElementById("countdown");
    countdown.textContent = remaining > 0
      ? `${s.countdown_label || "Còn lại"}: ${formatMinutesSeconds(remaining)}`
      : "";
    const sessionRemaining = document.getElementById("sessionRemaining");
    if (s.portal_session_status === "active") {
      sessionRemaining.textContent = formatMinutesSeconds(s.portal_session_remaining_seconds);
      sessionRemaining.title = "Thời gian còn lại do cổng AWING báo cáo";
    } else if (s.portal_session_status === "expired") {
      sessionRemaining.textContent = "00:00";
      sessionRemaining.title = "Phiên Wi-Fi đã hết hạn";
    } else if (s.portal_session_status === "checking") {
      sessionRemaining.textContent = "Đang đọc…";
      sessionRemaining.title = "Đang lấy thời hạn phiên từ cổng AWING";
    } else {
      sessionRemaining.textContent = "--:--";
      sessionRemaining.title = "Cổng AWING chưa cung cấp thời hạn phiên";
    }

    // Power button
    const wrap = document.getElementById("powerWrap");
    const running = Boolean(s.is_running) || ["WATCHING", "CONNECTED", "RECONNECTING"].includes(key);
    wrap.classList.toggle("is-on", running && key !== "RECONNECTING");
    wrap.classList.toggle("is-reconnecting", key === "RECONNECTING");
    document.getElementById("powerLabel").textContent = running ? "TẮT" : "BẬT";

    // Stats
    document.getElementById("statLastCheck").textContent = s.last_check || "Chưa kiểm tra";
    document.getElementById("statReconnects").textContent = String(s.reconnect_count ?? 0);

    // Lock UI
    const lockPill = document.getElementById("headerLockPill");
    const lockIcon = document.getElementById("headerLockIcon");
    lockPill.classList.toggle("locked", Boolean(s.locked));
    document.getElementById("headerLockText").textContent = s.locked ? "Đã khóa" : "Chưa khóa";
    lockIcon.innerHTML = s.locked
      ? '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>'
      : '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.6-1.7"/>';

    const pinTag = document.getElementById("pinStatusTag");
    pinTag.textContent = s.has_pin ? "Đã thiết lập" : "Chưa thiết lập";
    pinTag.classList.toggle("is-set", Boolean(s.has_pin));

    const toggleLockBtn = document.getElementById("toggleLockBtn");
    toggleLockBtn.classList.toggle("amber", !s.locked);
    document.getElementById("toggleLockLabel").textContent = s.locked ? "Mở khóa" : "Khóa điều khiển";

    const update = s.update || {};
    const updateStatus = document.getElementById("updateStatus");
    updateStatus.textContent = update.message || "Chưa kiểm tra cập nhật.";
    const checkUpdateBtn = document.getElementById("checkUpdateBtn");
    checkUpdateBtn.disabled = !update.enabled || update.status === "checking" || update.status === "downloading";
    document.getElementById("restartUpdateBtn").style.display = update.ready ? "inline-flex" : "none";
    const mainUpdateBtn = document.getElementById("mainUpdateBtn");
    const downloading = update.status === "downloading";
    mainUpdateBtn.style.display = update.ready || downloading ? "inline-flex" : "none";
    mainUpdateBtn.disabled = !update.ready;
    mainUpdateBtn.classList.toggle("primary", Boolean(update.ready));
    document.getElementById("mainUpdateLabel").textContent = update.ready ? "Update" : "Đang tải bản mới...";

    // Settings inputs (don't clobber while user is editing)
    if (!settingsDirty) {
      document.getElementById("checkEveryInput").value = s.check_every ?? 30;
      document.getElementById("waitBeforeInput").value = s.wait_before_click ?? 0;
      const sw = document.getElementById("autostartSwitch");
      sw.classList.toggle("on", Boolean(s.autostart));
      sw.setAttribute("aria-checked", String(Boolean(s.autostart)));
      const closeToTraySw = document.getElementById("closeToTraySwitch");
      closeToTraySw.classList.toggle("on", s.close_to_tray !== false);
      closeToTraySw.setAttribute("aria-checked", String(s.close_to_tray !== false));
      const fastLoginSw = document.getElementById("fastLoginSwitch");
      fastLoginSw.classList.toggle("on", s.fast_login !== false);
      fastLoginSw.setAttribute("aria-checked", String(s.fast_login !== false));
    }

    // Logs
    if (Array.isArray(s.logs) && s.logs.length !== lastLogCount) {
      lastLogCount = s.logs.length;
      const consoleEl = document.getElementById("logConsole");
      consoleEl.innerHTML = "";
      for (const line of s.logs) {
        const div = document.createElement("div");
        div.className = "log-line";
        let prefix = "", body = line;
        if (line.startsWith("[") && line.indexOf("]") > 0 && line.indexOf("]") < 12) {
          const i = line.indexOf("]") + 1;
          prefix = line.slice(0, i);
          body = line.slice(i);
        }
        const low = body.toLowerCase();
        let cls = "log-info";
        if (low.includes("lỗi") || low.includes("error") || low.includes("không có kết nối") || low.includes("thất bại")) cls = "log-err";
        else if (low.includes("cảnh báo") || low.includes("kết nối lại") || low.includes("đã khóa")) cls = "log-warn";
        else if (low.includes("sẵn sàng") || low.includes("bình thường") || low.includes("đã lưu") || low.includes("thành công") || low.includes("đã kết nối")) cls = "log-ok";

        const tsSpan = document.createElement("span");
        tsSpan.className = "log-ts";
        tsSpan.textContent = prefix;
        const msgSpan = document.createElement("span");
        msgSpan.className = cls;
        msgSpan.textContent = body;
        div.appendChild(tsSpan);
        div.appendChild(msgSpan);
        consoleEl.appendChild(div);
      }
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  }

  // PIN Verify Modal helper
  function openPinVerify(promptText, onSubmit) {
    pinModalHandler = onSubmit;
    document.getElementById("pinVerifyPrompt").textContent = promptText;
    document.getElementById("pinVerifyError").textContent = "";
    const inp = document.getElementById("pinVerifyInput");
    inp.value = "";
    document.getElementById("pinVerifyModal").classList.add("open");
    setTimeout(() => inp.focus(), 40);
  }

  function closePinVerify() {
    document.getElementById("pinVerifyModal").classList.remove("open");
    pinModalHandler = null;
  }

  async function submitPinVerify() {
    const pin = document.getElementById("pinVerifyInput").value.trim();
    if (!pin) {
      document.getElementById("pinVerifyError").textContent = "Vui lòng nhập mã PIN.";
      return;
    }
    if (pinModalHandler) {
      const err = await pinModalHandler(pin);
      if (err) {
        document.getElementById("pinVerifyError").textContent = err;
        document.getElementById("pinVerifyInput").value = "";
        document.getElementById("pinVerifyInput").focus();
      } else {
        closePinVerify();
      }
    }
  }

  document.getElementById("pinVerifyCancel").addEventListener("click", closePinVerify);
  document.getElementById("pinVerifySubmit").addEventListener("click", submitPinVerify);
  document.getElementById("pinVerifyInput").addEventListener("keydown", e => {
    if (e.key === "Enter") submitPinVerify();
    if (e.key === "Escape") closePinVerify();
  });

  // Exposed for Python native WM_CLOSE veto when locked
    window.__openClosePinModal = function() {
    openPinVerify("Nhập mã PIN để thoát ứng dụng:", async (pin) => {
      const res = await window.pywebview.api.request_close(pin);
      if (res && res.ok) return null;
      return (res && res.error) || "Mã PIN không đúng.";
    });
  };

  window.__requestStopBot = function() {
    openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để tắt tự động kết nối:", async (pin) => {
      const r2 = await window.pywebview.api.toggle_bot(pin);
      if (r2 && r2.ok) { renderState(r2.state); showToast("Đã tắt tự động kết nối."); return null; }
      return (r2 && r2.error) || "Mã PIN không đúng.";
    });
  };

  // Set / Change PIN Modal
  function openSetPinModal() {
    document.getElementById("setPinTitle").textContent = appState.has_pin ? "Đổi mã PIN bảo vệ" : "Đặt mã PIN bảo vệ";
    document.getElementById("curPinGroup").style.display = appState.has_pin ? "flex" : "none";
    document.getElementById("curPinInput").value = "";
    document.getElementById("newPinInput").value = "";
    document.getElementById("confirmPinInput").value = "";
    document.getElementById("setPinError").textContent = "";
    document.getElementById("setPinModal").classList.add("open");
    setTimeout(() => (appState.has_pin ? document.getElementById("curPinInput") : document.getElementById("newPinInput")).focus(), 40);
  }

  function closeSetPinModal() {
    document.getElementById("setPinModal").classList.remove("open");
  }

  async function submitSetPin() {
    const cur = document.getElementById("curPinInput").value;
    const np = document.getElementById("newPinInput").value;
    const cp = document.getElementById("confirmPinInput").value;
    const res = await window.pywebview.api.set_pin(cur, np, cp);
    if (!res.ok) {
      document.getElementById("setPinError").textContent = res.error || "Không thể lưu mã PIN.";
      return;
    }
    renderState(res.state);
    closeSetPinModal();
    showToast("Đã cập nhật mã PIN bảo vệ.");
  }

  document.getElementById("setPinBtn").addEventListener("click", openSetPinModal);
  document.getElementById("setPinCancel").addEventListener("click", closeSetPinModal);
  document.getElementById("setPinSubmit").addEventListener("click", submitSetPin);
  ["curPinInput", "newPinInput", "confirmPinInput"].forEach(id => {
    document.getElementById(id).addEventListener("keydown", e => {
      if (e.key === "Enter") submitSetPin();
      if (e.key === "Escape") closeSetPinModal();
    });
  });

  // Power Button Action
  document.getElementById("powerBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.toggle_bot("");
    if (res.need_pin) {
      openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để tắt tự động kết nối:", async (pin) => {
        const r2 = await window.pywebview.api.toggle_bot(pin);
        if (r2.ok) { renderState(r2.state); showToast("Đã tắt tự động kết nối."); return null; }
        return r2.error || "Mã PIN không đúng.";
      });
    } else if (res.ok) {
      renderState(res.state);
    }
  });

  // Reconnect Now
  document.getElementById("reconnectBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.reconnect_now();
    if (res.state) renderState(res.state);
    showToast("Đang thực hiện kết nối lại...");
  });

  // Check Network
  document.getElementById("checkNetBtn").addEventListener("click", async () => {
    const btn = document.getElementById("checkNetBtn");
    const lbl = document.getElementById("checkNetLabel");
    btn.disabled = true;
    lbl.textContent = "Đang kiểm tra...";
    try {
      const res = await window.pywebview.api.check_network();
      if (res.state) renderState(res.state);
      if (res && res.checking) {
        showToast("Đang kiểm tra kết nối mạng...");
      } else if (res && res.ok) {
        showToast(res.connected ? "Internet hoạt động bình thường." : "Chưa có kết nối Internet.");
      } else if (res && res.error) {
        showToast(res.error);
      }
    } catch (e) {
      showToast("Lỗi kiểm tra mạng.");
    } finally {
      btn.disabled = false;
      lbl.textContent = "Kiểm tra mạng";
    }
  });

  document.getElementById("checkUpdateBtn").addEventListener("click", async () => {
    try {
      const update = await window.pywebview.api.check_updates();
      const state = await window.pywebview.api.get_state();
      state.update = update;
      renderState(state);
    } catch (e) {
      showToast("Không thể kiểm tra cập nhật.");
    }
  });

  document.getElementById("mainUpdateBtn").addEventListener("click", () => {
    document.getElementById("restartUpdateBtn").click();
  });

  let aboutText = "";
  document.getElementById("aboutBtn").addEventListener("click", async () => {
    try {
      const info = await window.pywebview.api.get_about_info();
      aboutText = [info.name, ...info.details.map(([key, value]) => `${key}: ${value}`)].join("\n");
      document.getElementById("aboutTitle").textContent = info.name;
      document.getElementById("aboutDetails").textContent = aboutText;
      document.getElementById("aboutModal").classList.add("open");
    } catch (error) {
      showToast("Không thể đọc thông tin phiên bản.");
    }
  });
  document.getElementById("aboutCloseBtn").addEventListener("click", () => {
    document.getElementById("aboutModal").classList.remove("open");
  });
  document.getElementById("aboutCopyBtn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(aboutText);
    } catch (_) {
      const temp = document.createElement("textarea");
      temp.value = aboutText;
      document.body.appendChild(temp);
      temp.select();
      document.execCommand("copy");
      temp.remove();
    }
    showToast("Đã sao chép thông tin phiên bản.");
  });

  document.getElementById("restartUpdateBtn").addEventListener("click", async () => {
    const beginUpdate = async (pin) => {
      const result = await window.pywebview.api.restart_to_update(pin);
      if (result.need_pin) return result.error || "Cần xác thực mã PIN.";
      if (!result.ok) {
        showToast(result.error || "Không thể khởi chạy bộ cài.");
        return null;
      }
      showToast("Đang cài bản mới và khởi động lại ứng dụng...");
      return null;
    };

    try {
      const result = await beginUpdate("");
      if (result) {
        openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để cập nhật và khởi động lại:", async (pin) => {
          const retry = await beginUpdate(pin);
          return retry || null;
        });
      }
    } catch (e) {
      showToast("Không thể khởi chạy bộ cài cập nhật.");
    }
  });

  // Lock / Unlock
  async function handleToggleLock() {
    const res = await window.pywebview.api.toggle_lock("");
    if (res.need_set_pin) {
      switchTab("settings");
      openSetPinModal();
      return;
    }
    if (res.need_pin) {
      openPinVerify("Nhập mã PIN để mở khóa điều khiển:", async (pin) => {
        const r2 = await window.pywebview.api.toggle_lock(pin);
        if (r2.ok) { renderState(r2.state); showToast("Đã mở khóa điều khiển."); return null; }
        return r2.error || "Mã PIN không đúng.";
      });
      return;
    }
    if (res.ok) {
      renderState(res.state);
      showToast("Đã khóa điều khiển bằng mã PIN.");
    }
  }

  document.getElementById("toggleLockBtn").addEventListener("click", handleToggleLock);
  document.getElementById("headerLockPill").addEventListener("click", handleToggleLock);

  // Settings steppers & switch
  function scheduleSettingsSave() {
    settingsDirty = true;
    clearTimeout(settingsSaveTimer);
    settingsSaveTimer = setTimeout(saveSettings, 350);
  }

  function bindStepper(inputId, minusId, plusId, step, min, max) {
    const inp = document.getElementById(inputId);
    inp.addEventListener("input", () => { settingsDirty = true; });
    inp.addEventListener("change", scheduleSettingsSave);
    document.getElementById(minusId).addEventListener("click", () => {
      const v = Math.max(min, (parseInt(inp.value, 10) || min) - step);
      inp.value = v;
      scheduleSettingsSave();
    });
    document.getElementById(plusId).addEventListener("click", () => {
      const v = Math.min(max, (parseInt(inp.value, 10) || min) + step);
      inp.value = v;
      scheduleSettingsSave();
    });
  }
  bindStepper("checkEveryInput", "ceMinus", "cePlus", 5, 5, 3600);
  bindStepper("waitBeforeInput", "wbMinus", "wbPlus", 1, 0, 60);

  const autoSw = document.getElementById("autostartSwitch");
  function toggleAutostartSw() {
    const on = !autoSw.classList.contains("on");
    autoSw.classList.toggle("on", on);
    autoSw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  autoSw.addEventListener("click", toggleAutostartSw);
  autoSw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleAutostartSw(); } });
  const closeToTraySw = document.getElementById("closeToTraySwitch");
  function toggleCloseToTray() {
    const on = !closeToTraySw.classList.contains("on");
    closeToTraySw.classList.toggle("on", on);
    closeToTraySw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  const fastLoginSw = document.getElementById("fastLoginSwitch");
  function toggleFastLogin() {
    const on = !fastLoginSw.classList.contains("on");
    fastLoginSw.classList.toggle("on", on);
    fastLoginSw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  fastLoginSw.addEventListener("click", toggleFastLogin);
  fastLoginSw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleFastLogin(); } });
  closeToTraySw.addEventListener("click", toggleCloseToTray);
  closeToTraySw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleCloseToTray(); } });

  async function saveSettings() {
    if (settingsSaveInProgress) {
      settingsSavePending = true;
      return;
    }
    settingsSavePending = false;
    settingsSaveInProgress = true;
    try {
      const ce = document.getElementById("checkEveryInput").value;
      const wb = document.getElementById("waitBeforeInput").value;
      const auto = autoSw.classList.contains("on");
      const closeToTray = closeToTraySw.classList.contains("on");
      const fastLogin = fastLoginSw.classList.contains("on");

      const doSave = async (pin) => {
        const res = await window.pywebview.api.save_settings(ce, wb, auto, pin, closeToTray, fastLogin);
        if (res.ok) {
          settingsDirty = false;
          renderState(res.state);
          showToast(res.warning ? res.warning : "Đã lưu cài đặt tự động.");
          return null;
        }
        return res;
      };

      const first = await doSave("");
      if (first && first.need_pin) {
        openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để lưu cài đặt:", async (pin) => {
          const second = await doSave(pin);
          return second ? (second.error || "Mã PIN không đúng.") : null;
        });
      } else if (first && first.error) {
        showToast(first.error);
      }
    } catch (e) {
      showToast("Không thể lưu cài đặt.");
    } finally {
      settingsSaveInProgress = false;
      if (settingsSavePending) scheduleSettingsSave();
    }
  }

  // Logs
  document.getElementById("clearLogsBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.clear_logs();
    if (res.state) renderState(res.state);
  });

  document.getElementById("openFolderBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.open_log_folder();
    if (!res.ok) showToast(res.error || "Không thể mở thư mục.");
  });

  // Bootstrap & periodic sync
  async function syncState() {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
      const s = await window.pywebview.api.get_state();
      renderState(s);
    } catch (e) {}
  }

  window.addEventListener("pywebviewready", () => {
    syncState();
    setInterval(syncState, 1200);
  });
</script>
</body>
</html>
"""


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
                except Exception:
                    pass
                try:
                    window.evaluate_js("window.__requestStopBot && window.__requestStopBot()")
                except Exception:
                    pass
                return
            bridge.toggle_bot("")
        except Exception:
            pass

    def _reconnect(_icon=None, _item=None):
        try:
            bridge.reconnect_now()
        except Exception:
            pass

    def _quit(_icon=None, _item=None):
        try:
            res = bridge.request_close("")
            if not res.get("ok"):
                # Locked: show window so user can enter PIN via existing flow.
                try:
                    window.show()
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
    import webview  # Imported lazily so Tkinter fallback works even without pywebview

    bridge = WebUIBridge(auto_start_bot=auto_start_bot)
    title = "AWING Auto-Connect"
    icon_path = get_icon_path()

    window = webview.create_window(
        title=title,
        html=LIQUID_GLASS_HTML,
        js_api=bridge,
        width=480,
        height=820,
        min_size=(440, 720),
        resizable=True,
        background_color="#060B18",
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
    bridge._set_tray_window_hidden(bool(start_hidden))

    def _on_started() -> None:
        # Apply Windows 11 dark titlebar + custom Wi-Fi shield icon once window exists
        for _ in range(25):
            hwnd = _find_window_hwnd(title)
            if hwnd:
                _apply_win32_chrome(hwnd, icon_path)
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
