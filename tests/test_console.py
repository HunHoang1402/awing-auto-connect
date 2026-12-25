"""Tests for the foreground console runner."""

import threading
from unittest import mock

from app import console
from app.core import BotController


def test_console_polls_portal_session_for_fast_detection() -> None:
    """Console mode must feed the portal countdown so the 30 s window is active."""
    ctrl = BotController()
    stop = threading.Event()
    seen: list[int | None] = []

    def record(seconds: int | None) -> None:
        seen.append(seconds)
        stop.set()

    with (
        mock.patch.object(console, "read_session_remaining_seconds", return_value=120),
        mock.patch.object(ctrl, "update_portal_session", side_effect=record),
    ):
        console._poll_portal_session(ctrl, stop)

    assert seen == [120]
    ctrl.close()
