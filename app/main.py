"""Application entrypoint for AWING Auto-Connect desktop app."""

from __future__ import annotations

import argparse
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

# Ensure package root is importable when executed as a script or frozen .exe
if not getattr(sys, "frozen", False):
    _ROOT = Path(__file__).resolve().parent.parent
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))

from app.security import acquire_single_instance_mutex, release_single_instance_mutex  # noqa: E402
from app.ui import AWINGAutoConnectApp, enable_dpi_awareness  # noqa: E402
from app.web_ui import get_icon_path, run_web_ui  # noqa: E402


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--minimized", action="store_true", help="Start hidden in system tray")
    parser.add_argument("--start-bot", action="store_true", help="Start bot monitoring automatically")
    return parser.parse_args(argv)


def _run_tk_fallback(*, auto_start_bot: bool) -> int:
    root = tk.Tk()
    icon_path = get_icon_path()
    if icon_path and sys.platform == "win32":
        try:
            root.iconbitmap(default=str(icon_path))
        except Exception:
            pass
    AWINGAutoConnectApp(root, auto_start_bot=auto_start_bot)
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(list(argv) if argv is not None else sys.argv[1:])
    enable_dpi_awareness()

    # Respect user choice: no auto-run on boot is configured elsewhere.
    # --minimized only hides window to tray; bot starts only when requested.
    auto_start_bot = bool(args.start_bot)
    start_hidden = bool(args.minimized)

    mutex_handle = acquire_single_instance_mutex()
    if mutex_handle is None:
        hidden_root = tk.Tk()
        hidden_root.withdraw()
        messagebox.showinfo(
            "AWING Auto-Connect",
            "Ứng dụng AWING Auto-Connect đang chạy rồi.\nVui lòng kiểm tra biểu tượng ở khay hệ thống hoặc cửa sổ hiện có.",
            parent=hidden_root,
        )
        hidden_root.destroy()
        return 0

    try:
        try:
            return run_web_ui(auto_start_bot=auto_start_bot, start_hidden=start_hidden)
        except Exception:
            # Tk fallback has no system tray mode; show window normally.
            return _run_tk_fallback(auto_start_bot=auto_start_bot)
    finally:
        release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
