"""AWING Auto-Connect Tkinter desktop UI (Shield Dark + Connected Green design system)."""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from datetime import datetime
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Any

from app.about import APP_NAME, format_about_text
from app.core import BotConfig, BotController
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

# ---------------------------------------------------------------------------
# Design System Tokens (ui-ux-pro-max: Shield Dark + Connected Green)
# ---------------------------------------------------------------------------
THEME = {
    "bg_window": "#0B1220",
    "bg_card": "#141D2F",
    "bg_sub": "#0F172A",
    "bg_console": "#080D18",
    "bg_input": "#0D1526",
    "border_card": "#23314A",
    "border_sub": "#1E2B42",
    "border_focus": "#38BDF8",
    "text_primary": "#F8FAFC",
    "text_secondary": "#CBD5E1",
    "text_muted": "#94A3B8",
    # Semantic action colors (WCAG AA/AAA verified)
    "green_bg": "#22C55E",
    "green_hover": "#16A34A",
    "green_active": "#15803D",
    "green_fg": "#052E16",
    "red_bg": "#DC2626",
    "red_hover": "#EF4444",
    "red_active": "#B91C1C",
    "red_fg": "#FFFFFF",
    "blue_bg": "#2563EB",
    "blue_hover": "#3B82F6",
    "blue_active": "#1D4ED8",
    "blue_fg": "#FFFFFF",
    "amber_bg": "#F59E0B",
    "amber_hover": "#FBBF24",
    "amber_active": "#D97706",
    "amber_fg": "#0F172A",
    "sec_bg": "#1E293B",
    "sec_hover": "#283548",
    "sec_active": "#334155",
    "sec_border": "#334155",
    "sec_fg": "#F1F5F9",
    "disabled_bg": "#172033",
    "disabled_fg": "#64748B",
}

STATUS_META: dict[str, dict[str, str]] = {
    "STOPPED": {
        "label": "ĐÃ TẮT",
        "desc": "Bot đang dừng. Bấm BẬT để tự động duy trì kết nối Wi-Fi AWING.",
        "pill_bg": "#1E293B",
        "pill_border": "#475569",
        "pill_fg": "#CBD5E1",
        "accent": "#64748B",
        "emblem_bg": "#182235",
    },
    "WATCHING": {
        "label": "ĐANG BẬT",
        "desc": "Đang theo dõi trạng thái kết nối Internet định kỳ.",
        "pill_bg": "#172554",
        "pill_border": "#3B82F6",
        "pill_fg": "#BFDBFE",
        "accent": "#3B82F6",
        "emblem_bg": "#132144",
    },
    "CONNECTED": {
        "label": "ĐÃ KẾT NỐI",
        "desc": "Kết nối Internet đang hoạt động ổn định.",
        "pill_bg": "#052E16",
        "pill_border": "#22C55E",
        "pill_fg": "#BBF7D0",
        "accent": "#22C55E",
        "emblem_bg": "#0A2A1B",
    },
    "RECONNECTING": {
        "label": "ĐANG KẾT NỐI LẠI",
        "desc": "Đang tự động đăng nhập lại cổng Wi-Fi AWING...",
        "pill_bg": "#451A03",
        "pill_border": "#F59E0B",
        "pill_fg": "#FDE68A",
        "accent": "#F59E0B",
        "emblem_bg": "#331D0A",
    },
    "ERROR": {
        "label": "LỖI",
        "desc": "Gặp sự cố khi kết nối. Kiểm tra chi tiết trong nhật ký bên dưới.",
        "pill_bg": "#450A0A",
        "pill_border": "#EF4444",
        "pill_fg": "#FECACA",
        "accent": "#EF4444",
        "emblem_bg": "#331218",
    },
}

MAX_LOG_LINES = 1000
MIN_PIN_LENGTH = 4


# ---------------------------------------------------------------------------
# Windows DPI & Dark Titlebar Helpers
# ---------------------------------------------------------------------------
def enable_dpi_awareness() -> None:
    """Enable Windows DPI awareness so tkinter renders sharply on HiDPI screens."""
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


def _apply_dark_titlebar(window: tk.Misc) -> None:
    """Enable Windows 10/11 dark titlebar via DwmSetWindowAttribute."""
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        value = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 20H1+), fallback 19
        res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)
        )
        if res != 0:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 19, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        pass


def _pick_font(candidates: tuple[str, ...], fallback: str) -> str:
    try:
        available = set(tkfont.families())
        for name in candidates:
            if name in available:
                return name
    except Exception:
        pass
    return fallback


# ---------------------------------------------------------------------------
# Vector Drawing Primitives (Canvas)
# ---------------------------------------------------------------------------
def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


def _draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    fill: str,
    outline: str = "",
    width: float = 1.0,
    tags: str = "",
) -> int:
    pts = _rounded_rect_points(x1, y1, x2, y2, radius)
    return canvas.create_polygon(
        pts,
        smooth=True,
        splinesteps=16,
        fill=fill,
        outline=outline,
        width=width if outline else 0,
        tags=tags,
    )


def _draw_vector_icon(
    canvas: tk.Canvas,
    icon: str,
    cx: float,
    cy: float,
    size: float,
    color: str,
    bg_color: str = "",
) -> None:
    """Draw crisp geometric vector icons on a Tkinter Canvas (no emoji glyphs)."""
    s = size / 2.0
    w = max(1.6, size * 0.12)

    if icon == "power":
        # Power symbol: open circle arc + vertical stem
        canvas.create_arc(
            cx - s * 0.85, cy - s * 0.85, cx + s * 0.85, cy + s * 0.85,
            start=125, extent=290, style="arc", outline=color, width=w,
        )
        canvas.create_line(cx, cy - s * 0.95, cx, cy - s * 0.1, fill=color, width=w, capstyle="round")
    elif icon == "stop":
        # Rounded square stop icon
        r = s * 0.65
        canvas.create_rectangle(cx - r, cy - r, cx + r, cy + r, fill=color, outline=color)
    elif icon == "refresh":
        canvas.create_arc(
            cx - s * 0.8, cy - s * 0.8, cx + s * 0.8, cy + s * 0.8,
            start=40, extent=280, style="arc", outline=color, width=w,
        )
        # Arrowhead at top-right
        ax, ay = cx + s * 0.62, cy - s * 0.52
        canvas.create_polygon(
            ax + s * 0.28, ay - s * 0.18,
            ax + s * 0.25, ay + s * 0.35,
            ax - s * 0.25, ay + s * 0.08,
            fill=color, outline="",
        )
    elif icon == "globe":
        canvas.create_oval(cx - s * 0.85, cy - s * 0.85, cx + s * 0.85, cy + s * 0.85, outline=color, width=w)
        canvas.create_oval(cx - s * 0.4, cy - s * 0.85, cx + s * 0.4, cy + s * 0.85, outline=color, width=max(1.2, w * 0.8))
        canvas.create_line(cx - s * 0.82, cy, cx + s * 0.82, cy, fill=color, width=max(1.2, w * 0.8))
    elif icon == "lock":
        # Shackle
        canvas.create_arc(
            cx - s * 0.48, cy - s * 0.9, cx + s * 0.48, cy + s * 0.05,
            start=0, extent=180, style="arc", outline=color, width=w,
        )
        # Lock body
        canvas.create_rectangle(
            cx - s * 0.7, cy - s * 0.15, cx + s * 0.7, cy + s * 0.85,
            fill=color, outline=color,
        )
        if bg_color:
            canvas.create_oval(
                cx - s * 0.16, cy + s * 0.18, cx + s * 0.16, cy + s * 0.5,
                fill=bg_color, outline="",
            )
    elif icon == "unlock":
        # Open shackle
        canvas.create_arc(
            cx - s * 0.48, cy - s * 0.95, cx + s * 0.48, cy,
            start=25, extent=155, style="arc", outline=color, width=w,
        )
        canvas.create_rectangle(
            cx - s * 0.7, cy - s * 0.12, cx + s * 0.7, cy + s * 0.85,
            outline=color, width=w,
        )
    elif icon == "key":
        canvas.create_oval(cx - s * 0.85, cy - s * 0.42, cx - s * 0.05, cy + s * 0.38, outline=color, width=w)
        canvas.create_line(cx - s * 0.05, cy, cx + s * 0.85, cy, fill=color, width=w, capstyle="round")
        canvas.create_line(cx + s * 0.55, cy, cx + s * 0.55, cy + s * 0.35, fill=color, width=w, capstyle="round")
        canvas.create_line(cx + s * 0.82, cy, cx + s * 0.82, cy + s * 0.28, fill=color, width=w, capstyle="round")
    elif icon == "check":
        canvas.create_line(  # type: ignore[call-overload]
            cx - s * 0.75,
            cy + s * 0.05,
            cx - s * 0.15,
            cy + s * 0.6,
            cx + s * 0.8,
            cy - s * 0.55,
            fill=color,
            width=w,
            capstyle=tk.ROUND,
            joinstyle=tk.ROUND,
        )
    elif icon == "trash":
        canvas.create_line(cx - s * 0.75, cy - s * 0.5, cx + s * 0.75, cy - s * 0.5, fill=color, width=w, capstyle="round")
        canvas.create_line(cx - s * 0.3, cy - s * 0.78, cx + s * 0.3, cy - s * 0.78, fill=color, width=w, capstyle="round")
        canvas.create_rectangle(cx - s * 0.55, cy - s * 0.45, cx + s * 0.55, cy + s * 0.8, outline=color, width=max(1.4, w * 0.9))
    elif icon == "folder":
        canvas.create_polygon(
            cx - s * 0.85, cy - s * 0.65,
            cx - s * 0.2, cy - s * 0.65,
            cx, cy - s * 0.4,
            cx + s * 0.85, cy - s * 0.4,
            cx + s * 0.85, cy + s * 0.7,
            cx - s * 0.85, cy + s * 0.7,
            fill="", outline=color, width=max(1.4, w * 0.9), joinstyle="round",
        )
    elif icon == "wifi_shield":
        # Outer shield outline
        canvas.create_polygon(
            cx, cy - s * 0.92,
            cx + s * 0.82, cy - s * 0.58,
            cx + s * 0.72, cy + s * 0.25,
            cx, cy + s * 0.92,
            cx - s * 0.72, cy + s * 0.25,
            cx - s * 0.82, cy - s * 0.58,
            fill="", outline=color, width=max(1.8, w), joinstyle="round",
        )
        # Two crisp Wi-Fi signal arcs + dot inside
        canvas.create_arc(
            cx - s * 0.48, cy - s * 0.35, cx + s * 0.48, cy + s * 0.62,
            start=45, extent=90, style="arc", outline=color, width=max(1.6, w * 0.85),
        )
        canvas.create_arc(
            cx - s * 0.28, cy - s * 0.12, cx + s * 0.28, cy + s * 0.45,
            start=45, extent=90, style="arc", outline=color, width=max(1.6, w * 0.85),
        )
        r = max(1.6, s * 0.12)
        canvas.create_oval(cx - r, cy + s * 0.26 - r, cx + r, cy + s * 0.26 + r, fill=color, outline="")


# ---------------------------------------------------------------------------
# Custom Modern Components
# ---------------------------------------------------------------------------
class RoundedCard(tk.Canvas):
    """Sleek rounded container card with subtle hairline border."""

    def __init__(
        self,
        parent: tk.Misc,
        parent_bg: str = THEME["bg_window"],
        card_bg: str = THEME["bg_card"],
        border_color: str = THEME["border_card"],
        radius: int = 12,
        padx: int = 16,
        pady: int = 14,
        expand_body: bool = False,
    ) -> None:
        super().__init__(parent, bg=parent_bg, highlightthickness=0, bd=0, height=1)
        self._card_bg = card_bg
        self._border_color = border_color
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._expand_body = expand_body

        self.body = tk.Frame(self, bg=card_bg, bd=0, highlightthickness=0)
        self._win_id = self.create_window(padx, pady, window=self.body, anchor="nw")

        self.bind("<Configure>", self._on_canvas_configure)
        self.body.bind("<Configure>", self._on_body_configure)

    def _on_body_configure(self, _event: tk.Event) -> None:  # type: ignore[type-arg]
        if not self._expand_body:
            req_h = self.body.winfo_reqheight() + self._pady * 2
            if int(self.cget("height") or 0) != req_h:
                self.configure(height=req_h)
        self._redraw()

    def _on_canvas_configure(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        inner_w = max(10, event.width - self._padx * 2)
        self.itemconfigure(self._win_id, width=inner_w)
        if self._expand_body:
            if event.height > self._pady * 2 + 10:
                inner_h = max(10, event.height - self._pady * 2)
                self.itemconfigure(self._win_id, height=inner_h)
        else:
            req_h = self.body.winfo_reqheight() + self._pady * 2
            if req_h > 4 and int(self.cget("height") or 0) != req_h:
                self.configure(height=req_h)
        self._redraw()

    def _redraw(self) -> None:
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 4 or h < 4:
            return
        self.delete("card_bg")
        _draw_rounded_rect(
            self, 1, 1, w - 1, h - 1,
            radius=self._radius,
            fill=self._card_bg,
            outline=self._border_color,
            width=1,
            tags="card_bg",
        )
        self.tag_lower("card_bg")


class RoundedButton(tk.Canvas):
    """Custom rounded Canvas button with vector icon, hover/active/focus/disabled states."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        bg_color: str,
        hover_color: str,
        active_color: str,
        fg_color: str,
        parent_bg: str,
        border_color: str = "",
        icon: str | None = None,
        height: int = 38,
        width: int | None = None,
        radius: int = 9,
        font_spec: tuple[Any, ...] = ("Segoe UI", 9, "bold"),
    ) -> None:
        kwargs: dict[str, Any] = {
            "bg": parent_bg,
            "height": height,
            "highlightthickness": 0,
            "bd": 0,
            "cursor": "hand2",
            "takefocus": 1,
        }
        if width is not None:
            kwargs["width"] = width
        super().__init__(parent, **kwargs)

        self._text = text
        self._command = command
        self._bg = bg_color
        self._hover = hover_color
        self._active = active_color
        self._fg = fg_color
        self._border = border_color
        self._icon = icon
        self._radius = radius
        self._font = font_spec

        self._hovered = False
        self._pressed = False
        self._focused = False
        self._disabled = False

        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", self._on_key_invoke)
        self.bind("<space>", self._on_key_invoke)

    def configure_style(
        self,
        *,
        text: str | None = None,
        bg_color: str | None = None,
        hover_color: str | None = None,
        active_color: str | None = None,
        fg_color: str | None = None,
        border_color: str | None = None,
        icon: str | None = None,
    ) -> None:
        if text is not None:
            self._text = text
        if bg_color is not None:
            self._bg = bg_color
        if hover_color is not None:
            self._hover = hover_color
        if active_color is not None:
            self._active = active_color
        if fg_color is not None:
            self._fg = fg_color
        if border_color is not None:
            self._border = border_color
        if icon is not None:
            self._icon = icon
        self._redraw()

    def set_disabled(self, disabled: bool, text: str | None = None) -> None:
        self._disabled = disabled
        if text is not None:
            self._text = text
        self.configure(cursor="arrow" if disabled else "hand2")
        self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        if not self._disabled:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        if not self._disabled:
            self._pressed = True
            self._redraw()

    def _on_release(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and not self._disabled:
            w, h = self.winfo_width(), self.winfo_height()
            if 0 <= event.x <= w and 0 <= event.y <= h:
                self._command()

    def _on_focus_in(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        self._focused = True
        self._redraw()

    def _on_focus_out(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        self._focused = False
        self._redraw()

    def _on_key_invoke(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        if not self._disabled:
            self._command()

    def _redraw(self) -> None:
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 4 or h < 4:
            return
        self.delete("all")

        if self._disabled:
            fill = THEME["disabled_bg"]
            fg = THEME["disabled_fg"]
            outline = THEME["border_sub"]
        else:
            fill = self._active if self._pressed else (self._hover if self._hovered else self._bg)
            fg = self._fg
            outline = THEME["border_focus"] if self._focused else self._border

        _draw_rounded_rect(
            self, 1, 1, w - 1, h - 1,
            radius=self._radius,
            fill=fill,
            outline=outline,
            width=1.5 if self._focused else (1.0 if outline else 0.0),
        )

        cy = h / 2.0
        if self._icon:
            icon_sz = min(15.0, h * 0.42)
            # Measure approximate text width to center icon + text cleanly
            fnt = tkfont.Font(font=self._font)
            text_w = fnt.measure(self._text)
            gap = 8
            total_w = icon_sz + gap + text_w
            start_x = (w - total_w) / 2.0
            _draw_vector_icon(self, self._icon, start_x + icon_sz / 2.0, cy, icon_sz, fg, bg_color=fill)
            self.create_text(
                start_x + icon_sz + gap,
                cy,
                text=self._text,
                fill=fg,
                font=self._font,
                anchor="w",
            )
        else:
            self.create_text(w / 2.0, cy, text=self._text, fill=fg, font=self._font, anchor="center")


class StatusPill(tk.Canvas):
    """Rounded status or lock pill badge with vector indicator."""

    def __init__(
        self,
        parent: tk.Misc,
        parent_bg: str,
        font_spec: tuple[Any, ...],
        height: int = 30,
        icon: str | None = None,
    ) -> None:
        super().__init__(parent, bg=parent_bg, height=height, width=120, highlightthickness=0, bd=0)
        self._font = font_spec
        self._height = height
        self._text = ""
        self._bg = THEME["sec_bg"]
        self._border = THEME["border_card"]
        self._fg = THEME["text_secondary"]
        self._dot: str | None = None
        self._icon = icon

    def set_state(
        self,
        text: str,
        bg: str,
        border: str,
        fg: str,
        dot: str | None = None,
        icon: str | None = None,
    ) -> None:
        self._text = text
        self._bg = bg
        self._border = border
        self._fg = fg
        self._dot = dot
        if icon is not None:
            self._icon = icon

        fnt = tkfont.Font(font=self._font)
        text_w = fnt.measure(text)
        lead_w = 18 if (self._dot or self._icon) else 0
        width = max(92, text_w + lead_w + 26)
        self.configure(width=width, height=self._height)
        self._redraw(width, self._height)

    def _redraw(self, w: int, h: int) -> None:
        self.delete("all")
        _draw_rounded_rect(self, 1, 1, w - 1, h - 1, radius=h / 2.0, fill=self._bg, outline=self._border, width=1)
        cy = h / 2.0
        x_text = 14
        if self._icon:
            _draw_vector_icon(self, self._icon, 18, cy, 12, self._fg, bg_color=self._bg)
            x_text = 30
        elif self._dot:
            r = 4.0
            self.create_oval(14 - r, cy - r, 14 + r, cy + r, fill=self._dot, outline="")
            x_text = 24
        self.create_text(x_text, cy, text=self._text, fill=self._fg, font=self._font, anchor="w")


class ToggleSwitch(tk.Canvas):
    """Modern pill toggle switch for boolean settings."""

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.BooleanVar,
        parent_bg: str = THEME["bg_card"],
    ) -> None:
        super().__init__(
            parent,
            width=44,
            height=24,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            takefocus=1,
        )
        self._var = variable
        self._focused = False

        self.bind("<ButtonRelease-1>", self._toggle)
        self.bind("<space>", self._toggle)
        self.bind("<Return>", self._toggle)
        self.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self._var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _set_focus(self, val: bool) -> None:
        self._focused = val
        self._redraw()

    def _toggle(self, _e: tk.Event) -> None:  # type: ignore[type-arg]
        self._var.set(not bool(self._var.get()))

    def _redraw(self) -> None:
        self.delete("all")
        on = bool(self._var.get())
        track_fill = THEME["green_bg"] if on else "#26334D"
        outline = THEME["border_focus"] if self._focused else (THEME["green_bg"] if on else "#3B4B6B")
        _draw_rounded_rect(self, 1, 1, 43, 23, radius=11, fill=track_fill, outline=outline, width=1.2)
        cx = 32 if on else 12
        knob_fill = "#FFFFFF" if on else "#CBD5E1"
        self.create_oval(cx - 8, 4, cx + 8, 20, fill=knob_fill, outline="")


class NumericStepper(tk.Frame):
    """Dark rounded numeric stepper [ - | value | + ] replacing boxy ttk.Spinbox."""

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        min_val: int,
        max_val: int,
        step: int = 1,
        unit: str = "s",
        font_spec: tuple[Any, ...] = ("Segoe UI", 9, "bold"),
    ) -> None:
        super().__init__(
            parent,
            bg=THEME["bg_input"],
            highlightbackground=THEME["border_card"],
            highlightthickness=1,
            bd=0,
        )
        self._var = variable
        self._min = min_val
        self._max = max_val
        self._step = step

        btn_opts: dict[str, Any] = {
            "bg": THEME["sec_bg"],
            "activebackground": THEME["sec_active"],
            "fg": THEME["text_primary"],
            "activeforeground": THEME["text_primary"],
            "relief": "flat",
            "bd": 0,
            "width": 2,
            "font": font_spec,
            "cursor": "hand2",
        }
        tk.Button(self, text="−", command=lambda: self._delta(-self._step), **btn_opts).pack(side="left", fill="y")

        self.entry = tk.Entry(
            self,
            textvariable=self._var,
            width=5,
            justify="center",
            bg=THEME["bg_input"],
            fg=THEME["text_primary"],
            insertbackground=THEME["text_primary"],
            relief="flat",
            bd=0,
            font=font_spec,
        )
        self.entry.pack(side="left", padx=(4, 0), pady=4)

        if unit:
            tk.Label(
                self,
                text=unit,
                bg=THEME["bg_input"],
                fg=THEME["text_muted"],
                font=("Segoe UI", 8),
                padx=3,
            ).pack(side="left")

        tk.Button(self, text="+", command=lambda: self._delta(self._step), **btn_opts).pack(side="left", fill="y")

    def _delta(self, amount: int) -> None:
        try:
            cur = int(self._var.get().strip())
        except ValueError:
            cur = self._min
        nxt = max(self._min, min(self._max, cur + amount))
        self._var.set(str(nxt))


# ---------------------------------------------------------------------------
# Polished Dark Modal Dialogs (PIN Verify & Set/Change PIN)
# ---------------------------------------------------------------------------
class PinVerifyDialog(tk.Toplevel):
    """Modal dialog to verify the user's PIN."""

    def __init__(
        self,
        parent: tk.Misc,
        salt_hex: str,
        hash_hex: str,
        prompt_text: str = "Nhập mã PIN để tiếp tục:",
        title: str = "Xác thực mã PIN",
    ) -> None:
        super().__init__(parent)
        self.salt_hex = salt_hex
        self.hash_hex = hash_hex
        self.verified = False

        ui_font = _pick_font(("Segoe UI Variable Text", "Segoe UI"), "Segoe UI")
        self.title(title)
        self.configure(bg=THEME["bg_window"])
        self.resizable(False, False)
        parent_top = parent.winfo_toplevel()
        if isinstance(parent_top, (tk.Tk, tk.Toplevel)):
            self.transient(parent_top)
        self.grab_set()

        body = tk.Frame(self, bg=THEME["bg_window"], padx=22, pady=18)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text=prompt_text,
            bg=THEME["bg_window"],
            fg=THEME["text_primary"],
            font=(ui_font, 10, "bold"),
            justify="left",
            wraplength=330,
        ).pack(anchor="w", pady=(0, 12))

        entry_wrap = tk.Frame(
            body,
            bg=THEME["bg_input"],
            highlightbackground=THEME["border_card"],
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        entry_wrap.pack(fill="x", pady=(0, 6))

        self.pin_var = tk.StringVar()
        self.entry = tk.Entry(
            entry_wrap,
            textvariable=self.pin_var,
            show="•",
            width=26,
            bg=THEME["bg_input"],
            fg=THEME["text_primary"],
            insertbackground=THEME["text_primary"],
            relief="flat",
            bd=0,
            font=(ui_font, 11),
        )
        self.entry.pack(fill="x")
        self.entry.focus_set()

        self.error_var = tk.StringVar(value="")
        tk.Label(
            body,
            textvariable=self.error_var,
            bg=THEME["bg_window"],
            fg="#F87171",
            font=(ui_font, 9),
        ).pack(anchor="w", pady=(0, 12))

        btn_row = tk.Frame(body, bg=THEME["bg_window"])
        btn_row.pack(fill="x")

        RoundedButton(
            btn_row,
            text="Hủy",
            command=self._on_cancel,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_window"],
            width=84,
            height=34,
            font_spec=(ui_font, 9, "bold"),
        ).pack(side="right", padx=(8, 0))

        RoundedButton(
            btn_row,
            text="Xác nhận",
            command=self._on_submit,
            bg_color=THEME["blue_bg"],
            hover_color=THEME["blue_hover"],
            active_color=THEME["blue_active"],
            fg_color=THEME["blue_fg"],
            parent_bg=THEME["bg_window"],
            width=108,
            height=34,
            font_spec=(ui_font, 9, "bold"),
        ).pack(side="right")

        self.bind("<Return>", lambda _e: self._on_submit())
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self._center_over_parent(parent)
        _apply_dark_titlebar(self)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        x = max(0, px + (pw - w) // 2)
        y = max(0, py + (ph - h) // 2)
        self.geometry(f"+{x}+{y}")

    def _on_submit(self) -> None:
        pin = self.pin_var.get().strip()
        if not pin:
            self.error_var.set("Vui lòng nhập mã PIN.")
            return
        if verify_pin(pin, self.salt_hex, self.hash_hex):
            self.verified = True
            self.destroy()
        else:
            self.error_var.set("Mã PIN không đúng. Vui lòng thử lại.")
            self.pin_var.set("")
            self.entry.focus_set()

    def _on_cancel(self) -> None:
        self.verified = False
        self.destroy()


class SetPinDialog(tk.Toplevel):
    """Modal dialog to create or change the application PIN."""

    def __init__(
        self,
        parent: tk.Misc,
        existing_salt: str | None = None,
        existing_hash: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.existing_salt = existing_salt
        self.existing_hash = existing_hash
        self.has_existing = bool(existing_salt and existing_hash)
        self.new_pin: str | None = None

        ui_font = _pick_font(("Segoe UI Variable Text", "Segoe UI"), "Segoe UI")
        self.title("Đổi mã PIN" if self.has_existing else "Đặt mã PIN mới")
        self.configure(bg=THEME["bg_window"])
        self.resizable(False, False)
        parent_top = parent.winfo_toplevel()
        if isinstance(parent_top, (tk.Tk, tk.Toplevel)):
            self.transient(parent_top)
        self.grab_set()

        body = tk.Frame(self, bg=THEME["bg_window"], padx=22, pady=18)
        body.pack(fill="both", expand=True)

        tk.Label(
            body,
            text="Đổi mã PIN bảo vệ" if self.has_existing else "Thiết lập mã PIN bảo vệ",
            bg=THEME["bg_window"],
            fg=THEME["text_primary"],
            font=(ui_font, 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        tk.Label(
            body,
            text=f"Mã PIN cần ít nhất {MIN_PIN_LENGTH} ký tự.",
            bg=THEME["bg_window"],
            fg=THEME["text_muted"],
            font=(ui_font, 8),
            wraplength=330,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))

        self.current_var = tk.StringVar()
        self.new_var = tk.StringVar()
        self.confirm_var = tk.StringVar()

        def make_field(label_text: str, var: tk.StringVar) -> tk.Entry:
            tk.Label(
                body,
                text=label_text,
                bg=THEME["bg_window"],
                fg=THEME["text_secondary"],
                font=(ui_font, 9),
            ).pack(anchor="w")
            wrap = tk.Frame(
                body,
                bg=THEME["bg_input"],
                highlightbackground=THEME["border_card"],
                highlightthickness=1,
                padx=10,
                pady=5,
            )
            wrap.pack(fill="x", pady=(3, 10))
            ent = tk.Entry(
                wrap,
                textvariable=var,
                show="•",
                width=28,
                bg=THEME["bg_input"],
                fg=THEME["text_primary"],
                insertbackground=THEME["text_primary"],
                relief="flat",
                bd=0,
                font=(ui_font, 10),
            )
            ent.pack(fill="x")
            return ent

        first_entry: tk.Entry | None = None
        if self.has_existing:
            first_entry = make_field("Mã PIN hiện tại:", self.current_var)

        e_new = make_field("Mã PIN mới:", self.new_var)
        if first_entry is None:
            first_entry = e_new
        make_field("Nhập lại mã PIN mới:", self.confirm_var)

        self.error_var = tk.StringVar(value="")
        tk.Label(
            body,
            textvariable=self.error_var,
            bg=THEME["bg_window"],
            fg="#F87171",
            font=(ui_font, 9),
            wraplength=330,
            justify="left",
        ).pack(anchor="w", pady=(0, 10))

        btn_row = tk.Frame(body, bg=THEME["bg_window"])
        btn_row.pack(fill="x")

        RoundedButton(
            btn_row,
            text="Hủy",
            command=self._on_cancel,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_window"],
            width=84,
            height=34,
            font_spec=(ui_font, 9, "bold"),
        ).pack(side="right", padx=(8, 0))

        RoundedButton(
            btn_row,
            text="Lưu mã PIN",
            command=self._on_save,
            bg_color=THEME["blue_bg"],
            hover_color=THEME["blue_hover"],
            active_color=THEME["blue_active"],
            fg_color=THEME["blue_fg"],
            parent_bg=THEME["bg_window"],
            width=116,
            height=34,
            font_spec=(ui_font, 9, "bold"),
        ).pack(side="right")

        first_entry.focus_set()
        self.bind("<Return>", lambda _e: self._on_save())
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self._center_over_parent(parent)
        _apply_dark_titlebar(self)

    def _center_over_parent(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        x = max(0, px + (pw - w) // 2)
        y = max(0, py + (ph - h) // 2)
        self.geometry(f"+{x}+{y}")

    def _on_save(self) -> None:
        if self.has_existing:
            cur = self.current_var.get().strip()
            if not verify_pin(cur, self.existing_salt or "", self.existing_hash or ""):
                self.error_var.set("Mã PIN hiện tại không đúng.")
                return

        new_pin = self.new_var.get().strip()
        confirm = self.confirm_var.get().strip()

        if len(new_pin) < MIN_PIN_LENGTH:
            self.error_var.set(f"Mã PIN phải có ít nhất {MIN_PIN_LENGTH} ký tự.")
            return
        if new_pin != confirm:
            self.error_var.set("Mã PIN xác nhận không khớp.")
            return

        self.new_pin = new_pin
        self.destroy()

    def _on_cancel(self) -> None:
        self.new_pin = None
        self.destroy()


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------
class AWINGAutoConnectApp:
    """Main Tkinter desktop application for AWING Auto-Connect."""

    def __init__(self, root: tk.Tk, auto_start_bot: bool = False) -> None:
        self.root = root
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._closing = False
        self._checking_net = False

        # Pick crisp Windows 11 fonts with fallback
        self._font_display = _pick_font(("Segoe UI Variable Display", "Segoe UI"), "Segoe UI")
        self._font_ui = _pick_font(("Segoe UI Variable Text", "Segoe UI"), "Segoe UI")
        self._font_mono = _pick_font(("Cascadia Mono", "Consolas"), "Consolas")

        # Load persisted configuration
        self.cfg: dict[str, Any] = self._safe_load_config()
        self.locked: bool = bool(self.cfg.get("locked", False) and self._has_pin())

        # Build BotConfig from persisted settings with URL validation
        bot_config = self._build_bot_config_from_cfg(self.cfg)
        self.controller = BotController(
            config=bot_config,
            on_status=self._enqueue_status,
            on_log=self._enqueue_log,
        )

        self._configure_window()
        self._build_ui()
        self._sync_ui_from_state()
        _apply_dark_titlebar(self.root)

        # Start UI queue poller
        self.root.after(100, self._poll_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_request)

        if auto_start_bot:
            self.root.after(200, self._start_bot)

    # ------------------------------------------------------------------
    # Config & helpers
    # ------------------------------------------------------------------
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
            wait_before_click = max(0, min(60, int(cfg.get("wait_before_click", defaults.wait_before_click))))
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
        )

    # ------------------------------------------------------------------
    # Window & UI Construction
    # ------------------------------------------------------------------
    def _configure_window(self) -> None:
        self.root.title("AWING Auto-Connect")
        self.root.configure(bg=THEME["bg_window"])

        # Style dark scrollbar via clam theme
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Dark.Vertical.TScrollbar",
            gripcount=0,
            background="#26334D",
            darkcolor="#26334D",
            lightcolor="#26334D",
            troughcolor=THEME["bg_console"],
            bordercolor=THEME["bg_console"],
            arrowcolor="#64748B",
            relief="flat",
        )
        style.map(
            "Dark.Vertical.TScrollbar",
            background=[("active", "#3B4F73"), ("pressed", "#4B628A")],
        )

        # Scale window geometry proportionally for HiDPI displays
        try:
            dpi = self.root.winfo_fpixels("1i")
            scale = max(1.0, min(2.0, dpi / 96.0))
        except Exception:
            scale = 1.0

        width = int(680 * scale)
        height = int(760 * scale)
        min_w = int(620 * scale)
        min_h = int(680 * scale)

        self.root.minsize(min_w, min_h)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, bg=THEME["bg_window"], padx=18, pady=16)
        container.pack(fill="both", expand=True)

        # --------------------------------------------------------------
        # 1. Header Bar
        # --------------------------------------------------------------
        header = tk.Frame(container, bg=THEME["bg_window"])
        header.pack(fill="x", pady=(0, 14))

        # Vector Brand Mark
        brand_canvas = tk.Canvas(
            header, width=40, height=40, bg=THEME["bg_window"], highlightthickness=0, bd=0
        )
        brand_canvas.pack(side="left", padx=(0, 12))
        _draw_rounded_rect(brand_canvas, 1, 1, 39, 39, radius=10, fill="#162A4A", outline="#2E4B78", width=1.2)
        _draw_vector_icon(brand_canvas, "wifi_shield", 20, 20, 22, "#38BDF8")

        title_col = tk.Frame(header, bg=THEME["bg_window"])
        title_col.pack(side="left", fill="x", expand=True)

        tk.Label(
            title_col,
            text="AWING Auto-Connect",
            bg=THEME["bg_window"],
            fg=THEME["text_primary"],
            font=(self._font_display, 15, "bold"),
        ).pack(anchor="w")

        tk.Label(
            title_col,
            text="Tự động duy trì kết nối Wi-Fi AWING an toàn & ổn định",
            bg=THEME["bg_window"],
            fg=THEME["text_muted"],
            font=(self._font_ui, 9),
        ).pack(anchor="w")

        self.lock_pill = StatusPill(
            header,
            parent_bg=THEME["bg_window"],
            font_spec=(self._font_ui, 9, "bold"),
            height=30,
            icon="unlock",
        )
        self.lock_pill.pack(side="right", anchor="center")

        # --------------------------------------------------------------
        # 2. Hero Status & Primary Controls Card
        # --------------------------------------------------------------
        hero_card = RoundedCard(container, parent_bg=THEME["bg_window"], padx=18, pady=16)
        hero_card.pack(fill="x", pady=(0, 12))
        hero = hero_card.body

        status_row = tk.Frame(hero, bg=THEME["bg_card"])
        status_row.pack(fill="x")

        # Dynamic Status Emblem (left)
        self.emblem_canvas = tk.Canvas(
            status_row, width=46, height=46, bg=THEME["bg_card"], highlightthickness=0, bd=0
        )
        self.emblem_canvas.pack(side="left", padx=(0, 14))

        status_text_col = tk.Frame(status_row, bg=THEME["bg_card"])
        status_text_col.pack(side="left", fill="x", expand=True)

        tk.Label(
            status_text_col,
            text="TRẠNG THÁI HỆ THỐNG",
            bg=THEME["bg_card"],
            fg=THEME["text_muted"],
            font=(self._font_ui, 8, "bold"),
        ).pack(anchor="w")

        self.status_desc_var = tk.StringVar(value=STATUS_META["STOPPED"]["desc"])
        tk.Label(
            status_text_col,
            textvariable=self.status_desc_var,
            bg=THEME["bg_card"],
            fg=THEME["text_secondary"],
            font=(self._font_ui, 9),
            anchor="w",
            justify="left",
        ).pack(anchor="w", pady=(3, 0))

        self.status_pill = StatusPill(
            status_row,
            parent_bg=THEME["bg_card"],
            font_spec=(self._font_ui, 10, "bold"),
            height=32,
        )
        self.status_pill.pack(side="right", anchor="center", padx=(10, 0))

        # Metric Tiles Row (2 sleek elevated sub-tiles)
        metrics_row = tk.Frame(hero, bg=THEME["bg_card"])
        metrics_row.pack(fill="x", pady=(14, 14))
        metrics_row.columnconfigure(0, weight=1, uniform="metric")
        metrics_row.columnconfigure(1, weight=1, uniform="metric")

        tile_left = RoundedCard(
            metrics_row,
            parent_bg=THEME["bg_card"],
            card_bg=THEME["bg_sub"],
            border_color=THEME["border_sub"],
            radius=9,
            padx=12,
            pady=8,
        )
        tile_left.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        tk.Label(
            tile_left.body,
            text="LẦN KIỂM TRA CUỐI",
            bg=THEME["bg_sub"],
            fg=THEME["text_muted"],
            font=(self._font_ui, 7, "bold"),
        ).pack(anchor="w")
        self.last_check_var = tk.StringVar(value="Chưa kiểm tra")
        tk.Label(
            tile_left.body,
            textvariable=self.last_check_var,
            bg=THEME["bg_sub"],
            fg=THEME["text_primary"],
            font=(self._font_ui, 10, "bold"),
        ).pack(anchor="w", pady=(2, 0))

        tile_right = RoundedCard(
            metrics_row,
            parent_bg=THEME["bg_card"],
            card_bg=THEME["bg_sub"],
            border_color=THEME["border_sub"],
            radius=9,
            padx=12,
            pady=8,
        )
        tile_right.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        tk.Label(
            tile_right.body,
            text="SỐ LẦN KẾT NỐI LẠI",
            bg=THEME["bg_sub"],
            fg=THEME["text_muted"],
            font=(self._font_ui, 7, "bold"),
        ).pack(anchor="w")
        self.reconnect_count_var = tk.StringVar(value="0")
        tk.Label(
            tile_right.body,
            textvariable=self.reconnect_count_var,
            bg=THEME["bg_sub"],
            fg=THEME["text_primary"],
            font=(self._font_ui, 10, "bold"),
        ).pack(anchor="w", pady=(2, 0))

        # Primary ON/OFF CTA Button (46px tall, unmistakable)
        self.toggle_btn = RoundedButton(
            hero,
            text="BẬT TỰ ĐỘNG KẾT NỐI",
            command=self._on_toggle_clicked,
            bg_color=THEME["green_bg"],
            hover_color=THEME["green_hover"],
            active_color=THEME["green_active"],
            fg_color=THEME["green_fg"],
            parent_bg=THEME["bg_card"],
            icon="power",
            height=46,
            radius=10,
            font_spec=(self._font_display, 11, "bold"),
        )
        self.toggle_btn.pack(fill="x", pady=(0, 10))

        # Secondary Action Buttons Row
        sub_btns = tk.Frame(hero, bg=THEME["bg_card"])
        sub_btns.pack(fill="x")
        sub_btns.columnconfigure(0, weight=1, uniform="act")
        sub_btns.columnconfigure(1, weight=1, uniform="act")

        self.reconnect_btn = RoundedButton(
            sub_btns,
            text="Kết nối lại ngay",
            command=self._on_reconnect_now,
            bg_color=THEME["blue_bg"],
            hover_color=THEME["blue_hover"],
            active_color=THEME["blue_active"],
            fg_color=THEME["blue_fg"],
            parent_bg=THEME["bg_card"],
            icon="refresh",
            height=38,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.reconnect_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.check_net_btn = RoundedButton(
            sub_btns,
            text="Kiểm tra mạng",
            command=self._on_check_network,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            icon="globe",
            height=38,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.check_net_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # --------------------------------------------------------------
        # 3. Middle 2-Column Bento Row: Settings (Left) + Security (Right)
        # --------------------------------------------------------------
        mid_row = tk.Frame(container, bg=THEME["bg_window"])
        mid_row.pack(fill="x", pady=(0, 12))
        mid_row.columnconfigure(0, weight=11, uniform="mid")
        mid_row.columnconfigure(1, weight=9, uniform="mid")

        # 3a. Settings Card
        settings_card = RoundedCard(mid_row, parent_bg=THEME["bg_window"], padx=16, pady=14)
        settings_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        set_inner = settings_card.body

        tk.Label(
            set_inner,
            text="Cài đặt",
            bg=THEME["bg_card"],
            fg=THEME["text_primary"],
            font=(self._font_display, 10, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        grid_f = tk.Frame(set_inner, bg=THEME["bg_card"])
        grid_f.pack(fill="x")
        grid_f.columnconfigure(0, weight=1)

        tk.Label(
            grid_f,
            text="Chu kỳ kiểm tra",
            bg=THEME["bg_card"],
            fg=THEME["text_secondary"],
            font=(self._font_ui, 9),
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        self.check_every_var = tk.StringVar(value=str(self.controller.config.check_every))
        self.check_every_stepper = NumericStepper(
            grid_f,
            variable=self.check_every_var,
            min_val=5,
            max_val=3600,
            step=5,
            unit="s",
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.check_every_stepper.grid(row=0, column=1, sticky="e", pady=(0, 8))

        tk.Label(
            grid_f,
            text="Chờ trước khi bấm",
            bg=THEME["bg_card"],
            fg=THEME["text_secondary"],
            font=(self._font_ui, 9),
        ).grid(row=1, column=0, sticky="w", pady=(0, 10))

        self.wait_before_var = tk.StringVar(value=str(self.controller.config.wait_before_click))
        self.wait_before_stepper = NumericStepper(
            grid_f,
            variable=self.wait_before_var,
            min_val=0,
            max_val=60,
            step=1,
            unit="s",
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.wait_before_stepper.grid(row=1, column=1, sticky="e", pady=(0, 10))

        try:
            autostart_val = bool(get_autostart())
        except Exception:
            autostart_val = bool(self.cfg.get("autostart", False))
        self.autostart_var = tk.BooleanVar(value=autostart_val)

        auto_row = tk.Frame(set_inner, bg=THEME["bg_card"])
        auto_row.pack(fill="x", pady=(0, 12))
        tk.Label(
            auto_row,
            text="Tự khởi động cùng Windows",
            bg=THEME["bg_card"],
            fg=THEME["text_secondary"],
            font=(self._font_ui, 9),
        ).pack(side="left")
        self.autostart_switch = ToggleSwitch(auto_row, self.autostart_var, parent_bg=THEME["bg_card"])
        self.autostart_switch.pack(side="right")

        self.save_settings_btn = RoundedButton(
            set_inner,
            text="Lưu cài đặt",
            command=self._on_save_settings,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            icon="check",
            height=36,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.save_settings_btn.pack(fill="x", side="bottom")

        # 3b. Security Card
        security_card = RoundedCard(mid_row, parent_bg=THEME["bg_window"], padx=16, pady=14)
        security_card.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        sec_inner = security_card.body

        tk.Label(
            sec_inner,
            text="Bảo mật",
            bg=THEME["bg_card"],
            fg=THEME["text_primary"],
            font=(self._font_display, 10, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        self.pin_status_var = tk.StringVar(value="")
        tk.Label(
            sec_inner,
            textvariable=self.pin_status_var,
            bg=THEME["bg_card"],
            fg=THEME["text_secondary"],
            font=(self._font_ui, 9),
        ).pack(anchor="w", pady=(0, 10))

        self.set_pin_btn = RoundedButton(
            sec_inner,
            text="Đặt / Đổi mã PIN",
            command=self._on_set_pin,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            icon="key",
            height=36,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.set_pin_btn.pack(fill="x", pady=(0, 8))

        self.lock_btn = RoundedButton(
            sec_inner,
            text="Khóa điều khiển",
            command=self._on_toggle_lock,
            bg_color=THEME["amber_bg"],
            hover_color=THEME["amber_hover"],
            active_color=THEME["amber_active"],
            fg_color=THEME["amber_fg"],
            parent_bg=THEME["bg_card"],
            icon="lock",
            height=36,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.lock_btn.pack(fill="x", pady=(0, 8))

        self.about_btn = RoundedButton(
            sec_inner,
            text="About",
            command=self._show_about,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            height=36,
            radius=9,
            font_spec=(self._font_ui, 9, "bold"),
        )
        self.about_btn.pack(fill="x")

        tk.Label(
            sec_inner,
            text="Khi khóa: cần mã PIN để tắt bot, đổi cài đặt hoặc thoát.",
            bg=THEME["bg_card"],
            fg=THEME["text_muted"],
            font=(self._font_ui, 8),
            wraplength=220,
            justify="left",
        ).pack(anchor="w")

        # --------------------------------------------------------------
        # 4. Live Activity Log Console Card
        # --------------------------------------------------------------
        log_card = RoundedCard(container, parent_bg=THEME["bg_window"], padx=16, pady=12, expand_body=True)
        log_card.pack(fill="both", expand=True)
        log_inner = log_card.body

        log_header = tk.Frame(log_inner, bg=THEME["bg_card"])
        log_header.pack(fill="x", pady=(0, 8))

        tk.Label(
            log_header,
            text="Nhật ký hoạt động",
            bg=THEME["bg_card"],
            fg=THEME["text_primary"],
            font=(self._font_display, 10, "bold"),
        ).pack(side="left")

        RoundedButton(
            log_header,
            text="Mở thư mục",
            command=self._on_open_log_folder,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            icon="folder",
            width=114,
            height=28,
            radius=7,
            font_spec=(self._font_ui, 8, "bold"),
        ).pack(side="right", padx=(6, 0))

        RoundedButton(
            log_header,
            text="Xóa nhật ký",
            command=self._on_clear_logs,
            bg_color=THEME["sec_bg"],
            hover_color=THEME["sec_hover"],
            active_color=THEME["sec_active"],
            fg_color=THEME["sec_fg"],
            border_color=THEME["sec_border"],
            parent_bg=THEME["bg_card"],
            icon="trash",
            width=106,
            height=28,
            radius=7,
            font_spec=(self._font_ui, 8, "bold"),
        ).pack(side="right")

        log_frame = tk.Frame(
            log_inner,
            bg=THEME["bg_console"],
            highlightbackground=THEME["border_sub"],
            highlightthickness=1,
            bd=0,
        )
        log_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_frame,
            height=8,
            bg=THEME["bg_console"],
            fg=THEME["text_secondary"],
            insertbackground=THEME["text_primary"],
            selectbackground="#1E3A8A",
            selectforeground="#FFFFFF",
            font=(self._font_mono, 9),
            relief="flat",
            bd=0,
            padx=12,
            pady=10,
            wrap="word",
            state="disabled",
        )
        self.log_text.tag_configure("ts", foreground="#64748B")
        self.log_text.tag_configure("ok", foreground="#4ADE80")
        self.log_text.tag_configure("warn", foreground="#FBBF24")
        self.log_text.tag_configure("err", foreground="#F87171")
        self.log_text.tag_configure("info", foreground="#E2E8F0")

        scrollbar = ttk.Scrollbar(
            log_frame,
            orient="vertical",
            command=self.log_text.yview,
            style="Dark.Vertical.TScrollbar",
        )
        self.log_text.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        self._append_log("Ứng dụng AWING Auto-Connect sẵn sàng.")

    # ------------------------------------------------------------------
    # State synchronization & thread-safe callbacks
    # ------------------------------------------------------------------
    def _enqueue_status(self, status: str) -> None:
        self._ui_queue.put(("status", status))

    def _enqueue_log(self, message: str) -> None:
        self._ui_queue.put(("log", message))

    def _poll_queue(self) -> None:
        if self._closing:
            return
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "status":
                    self._apply_status(str(payload))
                elif kind == "log":
                    self._append_log(str(payload))
                elif kind == "net_check_done":
                    self._on_net_check_finished(bool(payload))
        except queue.Empty:
            pass

        self._refresh_metrics()
        self.root.after(150, self._poll_queue)

    def _sync_ui_from_state(self) -> None:
        self._apply_status(self.controller.status)
        self._refresh_metrics()
        self._refresh_security_ui()

    def _draw_status_emblem(self, meta: dict[str, str]) -> None:
        c = self.emblem_canvas
        c.delete("all")
        _draw_rounded_rect(
            c, 1, 1, 45, 45,
            radius=12,
            fill=meta["emblem_bg"],
            outline=meta["pill_border"],
            width=1.4,
        )
        _draw_vector_icon(c, "wifi_shield", 23, 23, 24, meta["accent"])

    def _apply_status(self, status: str) -> None:
        key = status.upper() if isinstance(status, str) else "STOPPED"
        meta = STATUS_META.get(key, STATUS_META["STOPPED"])

        self._draw_status_emblem(meta)
        self.status_pill.set_state(
            text=meta["label"],
            bg=meta["pill_bg"],
            border=meta["pill_border"],
            fg=meta["pill_fg"],
            dot=meta["accent"],
        )
        self.status_desc_var.set(meta["desc"])

        running = self.controller.is_running or key in {"WATCHING", "CONNECTED", "RECONNECTING"}
        if running:
            self.toggle_btn.configure_style(
                text="TẮT TỰ ĐỘNG KẾT NỐI",
                bg_color=THEME["red_bg"],
                hover_color=THEME["red_hover"],
                active_color=THEME["red_active"],
                fg_color=THEME["red_fg"],
                icon="stop",
            )
        else:
            self.toggle_btn.configure_style(
                text="BẬT TỰ ĐỘNG KẾT NỐI",
                bg_color=THEME["green_bg"],
                hover_color=THEME["green_hover"],
                active_color=THEME["green_active"],
                fg_color=THEME["green_fg"],
                icon="power",
            )

    def _refresh_metrics(self) -> None:
        last = self.controller.last_check
        self.last_check_var.set(last if last else "Chưa kiểm tra")
        self.reconnect_count_var.set(str(self.controller.reconnect_count))

    def _refresh_security_ui(self) -> None:
        has_pin = self._has_pin()
        self.pin_status_var.set("Mã PIN: Đã thiết lập" if has_pin else "Mã PIN: Chưa thiết lập")

        if self.locked:
            self.lock_pill.set_state(
                text="Đã khóa",
                bg="#451A03",
                border="#F59E0B",
                fg="#FDE68A",
                icon="lock",
            )
            self.lock_btn.configure_style(
                text="Mở khóa điều khiển",
                bg_color=THEME["sec_bg"],
                hover_color=THEME["sec_hover"],
                active_color=THEME["sec_active"],
                fg_color=THEME["sec_fg"],
                border_color=THEME["sec_border"],
                icon="unlock",
            )
        else:
            self.lock_pill.set_state(
                text="Chưa khóa",
                bg=THEME["sec_bg"],
                border=THEME["border_card"],
                fg=THEME["text_secondary"],
                icon="unlock",
            )
            self.lock_btn.configure_style(
                text="Khóa điều khiển",
                bg_color=THEME["amber_bg"],
                hover_color=THEME["amber_hover"],
                active_color=THEME["amber_active"],
                fg_color=THEME["amber_fg"],
                border_color="",
                icon="lock",
            )

    def _append_log(self, line: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        if line.startswith("[") and "]" in line[:12]:
            idx = line.index("]") + 1
            prefix = line[:idx]
            body = line[idx:]
        else:
            prefix = f"[{ts}]"
            body = f" {line}"

        low = body.lower()
        if any(k in low for k in ("lỗi", "error", "thất bại", "fail", "không có kết nối")):
            tag = "err"
        elif any(k in low for k in ("cảnh báo", "warning", "kết nối lại", "đã khóa")):
            tag = "warn"
        elif any(k in low for k in ("thành công", "bình thường", "sẵn sàng", "đã lưu", "đã kết nối", "connected")):
            tag = "ok"
        else:
            tag = "info"

        self.log_text.configure(state="normal")
        self.log_text.insert("end", prefix, "ts")
        self.log_text.insert("end", body + "\n", tag)

        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES + 1}.0")

        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------
    # PIN Verification Guard
    # ------------------------------------------------------------------
    def _require_pin_if_locked(self, action_desc: str) -> bool:
        if not self.locked or not self._has_pin():
            return True
        dlg = PinVerifyDialog(
            self.root,
            salt_hex=str(self.cfg["pin_salt"]),
            hash_hex=str(self.cfg["pin_hash"]),
            prompt_text=f"Điều khiển đang bị khóa.\nNhập mã PIN để {action_desc}:",
        )
        self.root.wait_window(dlg)
        return dlg.verified

    # ------------------------------------------------------------------
    # User Actions
    # ------------------------------------------------------------------
    def _start_bot(self) -> None:
        self.controller.start()
        self._apply_status(self.controller.status)

    def _on_toggle_clicked(self) -> None:
        if self.controller.is_running:
            if not self._require_pin_if_locked("tắt tự động kết nối"):
                return
            self.controller.stop()
            self._apply_status(self.controller.status)
        else:
            self._start_bot()

    def _on_reconnect_now(self) -> None:
        self._append_log("Người dùng yêu cầu kết nối lại ngay.")
        threading.Thread(target=self._run_reconnect_now, daemon=True).start()

    def _run_reconnect_now(self) -> None:
        try:
            self.controller.reconnect_now()
        except Exception as exc:
            self._enqueue_log(f"Lỗi khi kết nối lại: {exc}")

    def _on_check_network(self) -> None:
        if self._checking_net:
            return
        self._checking_net = True
        self.check_net_btn.set_disabled(True, text="Đang kiểm tra...")
        self._append_log("Đang kiểm tra kết nối Internet...")
        threading.Thread(target=self._run_check_network, daemon=True).start()

    def _run_check_network(self) -> None:
        ok = False
        try:
            ok = bool(self.controller.internet_ok())
        except Exception as exc:
            self._enqueue_log(f"Lỗi kiểm tra mạng: {exc}")
        self._ui_queue.put(("net_check_done", ok))

    def _on_net_check_finished(self, ok: bool) -> None:
        self._checking_net = False
        self.check_net_btn.set_disabled(False, text="Kiểm tra mạng")
        if ok:
            self._append_log("Kết quả kiểm tra: Internet đang hoạt động bình thường.")
        else:
            self._append_log("Kết quả kiểm tra: Không có kết nối Internet (cần đăng nhập Wi-Fi).")

    def _show_about(self) -> None:
        messagebox.showinfo(APP_NAME, f"{APP_NAME}\n\n{format_about_text()}", parent=self.root)

    def _on_save_settings(self) -> None:
        if not self._require_pin_if_locked("thay đổi cài đặt"):
            return

        try:
            check_every = int(self.check_every_var.get().strip())
            wait_before = int(self.wait_before_var.get().strip())
        except ValueError:
            messagebox.showerror(
                "Giá trị không hợp lệ",
                "Vui lòng nhập số nguyên hợp lệ cho các thông số thời gian.",
                parent=self.root,
            )
            return

        if not (5 <= check_every <= 3600):
            messagebox.showerror(
                "Giá trị không hợp lệ",
                "Chu kỳ kiểm tra phải nằm trong khoảng 5 đến 3600 giây.",
                parent=self.root,
            )
            return

        if not (0 <= wait_before <= 60):
            messagebox.showerror(
                "Giá trị không hợp lệ",
                "Thời gian chờ trước khi bấm phải nằm trong khoảng 0 đến 60 giây.",
                parent=self.root,
            )
            return

        defaults = BotConfig()
        portal_url = validate_url(str(self.cfg.get("portal_url", defaults.portal_url)), ALLOWED_PORTAL_HOSTS)
        check_url = validate_url(str(self.cfg.get("check_url", defaults.check_url)), ALLOWED_CHECK_HOSTS)

        new_bot_cfg = BotConfig(
            portal_url=portal_url,
            check_url=check_url,
            check_text=defaults.check_text,
            wait_before_click=wait_before,
            max_wait=defaults.max_wait,
            wait_after_click=defaults.wait_after_click,
            check_every=check_every,
        )

        autostart_enabled = bool(self.autostart_var.get())
        try:
            set_autostart(autostart_enabled, extra_args="--minimized")
        except Exception as exc:
            messagebox.showwarning(
                "Cảnh báo tự khởi động",
                f"Không thể cập nhật tự khởi động cùng Windows:\n{exc}",
                parent=self.root,
            )

        self.cfg["check_every"] = check_every
        self.cfg["wait_before_click"] = wait_before
        self.cfg["autostart"] = autostart_enabled
        self.cfg["portal_url"] = portal_url
        self.cfg["check_url"] = check_url
        self._safe_save_config()

        self.controller.update_config(new_bot_cfg)
        self._append_log(
            f"Đã lưu cài đặt (kiểm tra mỗi {check_every}s, chờ {wait_before}s, tự khởi động: {'Bật' if autostart_enabled else 'Tắt'})."
        )

    def _on_set_pin(self) -> None:
        dlg = SetPinDialog(
            self.root,
            existing_salt=self.cfg.get("pin_salt"),
            existing_hash=self.cfg.get("pin_hash"),
        )
        self.root.wait_window(dlg)
        if dlg.new_pin is None:
            return

        salt_hex, hash_hex = hash_pin(dlg.new_pin)
        self.cfg["pin_salt"] = salt_hex
        self.cfg["pin_hash"] = hash_hex
        self._safe_save_config()
        self._refresh_security_ui()
        self._append_log("Đã cập nhật mã PIN bảo vệ.")

    def _on_toggle_lock(self) -> None:
        if not self.locked:
            if not self._has_pin():
                messagebox.showinfo(
                    "Chưa có mã PIN",
                    "Vui lòng thiết lập mã PIN trước khi khóa điều khiển.",
                    parent=self.root,
                )
                self._on_set_pin()
                if not self._has_pin():
                    return
            self.locked = True
            self.cfg["locked"] = True
            self._safe_save_config()
            self._refresh_security_ui()
            self._append_log("Đã khóa điều khiển bằng mã PIN.")
        else:
            if not self._require_pin_if_locked("mở khóa điều khiển"):
                return
            self.locked = False
            self.cfg["locked"] = False
            self._safe_save_config()
            self._refresh_security_ui()
            self._append_log("Đã mở khóa điều khiển.")

    def _on_clear_logs(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _on_open_log_folder(self) -> None:
        try:
            app_dir = get_app_dir()
            app_dir.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(app_dir))  # type: ignore[attr-defined]
            else:
                self._append_log(f"Thư mục nhật ký: {app_dir}")
        except Exception as exc:
            messagebox.showerror("Lỗi", f"Không thể mở thư mục nhật ký:\n{exc}", parent=self.root)

    def _on_close_request(self) -> None:
        if not self._require_pin_if_locked("thoát ứng dụng"):
            return
        self._closing = True
        try:
            self.controller.stop()
        except Exception:
            pass
        self.root.destroy()
