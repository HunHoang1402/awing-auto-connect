"""Run the AWING monitor in the foreground and stream logs to the terminal."""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

from app.core import BotConfig, BotController
from app.portal import read_session_remaining_seconds
from app.security import load_config


def _configured_bot() -> BotConfig:
    """Load the same basic connection settings used by the desktop application."""
    try:
        saved: dict[str, Any] = load_config()
    except Exception:
        saved = {}

    defaults = BotConfig()
    values: dict[str, Any] = {}
    for field in ("portal_url", "check_url", "check_text"):
        if field in saved:
            values[field] = saved[field]

    values["fast_login"] = bool(saved.get("fast_login", defaults.fast_login))

    for field in ("wait_before_click", "max_wait", "wait_after_click", "check_every"):
        try:
            values[field] = int(saved.get(field, getattr(defaults, field)))
        except (TypeError, ValueError):
            values[field] = getattr(defaults, field)

    try:
        return BotConfig(**values)
    except (TypeError, ValueError):
        print("Cấu hình không hợp lệ; dùng cấu hình mặc định.", file=sys.stderr, flush=True)
        return defaults


def _print_status(status: str) -> None:
    print(f"[TRẠNG THÁI] {status}", flush=True)


def _print_log(message: str) -> None:
    print(message, flush=True)


def _poll_portal_session(controller: BotController, stop: threading.Event) -> None:
    """Keep the session countdown fresh so the 30 s fast-detection window works in console mode."""
    while not stop.is_set():
        try:
            controller.update_portal_session(read_session_remaining_seconds())
        except Exception:
            pass
        stop.wait(timeout=10.0)


def main() -> int:
    """Start monitoring until Ctrl+C, then stop the controller and its browser."""
    controller = BotController(
        config=_configured_bot(),
        on_status=_print_status,
        on_log=_print_log,
    )
    session_stop = threading.Event()
    print("AWING Auto-Connect đang chạy ở chế độ console. Nhấn Ctrl+C để dừng.", flush=True)
    try:
        controller.start()
        threading.Thread(
            target=_poll_portal_session,
            args=(controller, session_stop),
            name="AWINGPortalSession",
            daemon=True,
        ).start()
        while controller.is_running:
            time.sleep(0.25)
    except KeyboardInterrupt:
        print("Đang dừng bot...", flush=True)
    finally:
        session_stop.set()
        controller.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
