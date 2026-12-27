"""Application entrypoint for AWING Auto-Connect desktop app."""

from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path

# Ensure package root is importable when executed as a script or frozen .exe
if not getattr(sys, "frozen", False):
    _ROOT = Path(__file__).resolve().parent.parent
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))

from app.job_object import activate_job_object  # noqa: E402
from app.security import acquire_single_instance_mutex, release_single_instance_mutex  # noqa: E402
from app.web_ui import run_web_ui  # noqa: E402

TITLE = "AWING Auto-Connect"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--minimized", action="store_true", help="Start hidden in system tray")
    parser.add_argument("--start-bot", action="store_true", help="Start bot monitoring automatically")
    return parser.parse_args(argv)


def enable_dpi_awareness() -> None:
    """Enable Windows DPI awareness so the window renders sharply on HiDPI screens."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _message_box(text: str, *, error: bool = False) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
    else:
        print(text, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(list(argv) if argv is not None else sys.argv[1:])
    enable_dpi_awareness()

    # Respect user choice: no auto-run on boot is configured elsewhere.
    # --minimized only hides window to tray; bot starts only when requested.
    auto_start_bot = bool(args.start_bot)
    start_hidden = bool(args.minimized)

    mutex_handle = acquire_single_instance_mutex()
    if mutex_handle is None:
        _message_box(
            "Ứng dụng AWING Auto-Connect đang chạy rồi.\n"
            "Vui lòng kiểm tra biểu tượng ở khay hệ thống hoặc cửa sổ hiện có."
        )
        return 0

    try:
        if not activate_job_object():
            print("Warning: could not enable Job Object for browser cleanup.", file=sys.stderr)
        try:
            return run_web_ui(auto_start_bot=auto_start_bot, start_hidden=start_hidden)
        except Exception as exc:
            _message_box(
                f"Không mở được giao diện: {exc}\n"
                "Hãy cài Microsoft Edge WebView2 Runtime rồi mở lại ứng dụng.",
                error=True,
            )
            return 1
    finally:
        release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
