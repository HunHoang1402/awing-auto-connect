"""Read non-sensitive status information from the local AWING portal."""

from __future__ import annotations

import re
import urllib.request
from html.parser import HTMLParser

from app.security import ALLOWED_PORTAL_HOSTS, AllowedRedirectHandler, validate_url

AWING_SESSION_STATUS_URL = "http://192.168.200.1/"

_CLOCK_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{1,2})$")
_UNIT_RE = re.compile(
    r"(?:(\d+)\s*(?:h|hr|hours?|giờ))?\s*"
    r"(?:(\d+)\s*(?:m|min|minutes?|phút))?\s*"
    r"(?:(\d+)\s*(?:s|sec|seconds?|giây))?",
    re.IGNORECASE,
)


class _TableTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _duration_seconds(value: str) -> int | None:
    text = " ".join(value.strip().split())
    clock_match = _CLOCK_RE.fullmatch(text)
    if clock_match:
        hours, minutes, seconds = clock_match.groups()
        if hours is not None:
            return int(hours) * 3600 + int(minutes) * 60 + int(seconds)
        return int(minutes) * 60 + int(seconds)

    unit_match = _UNIT_RE.fullmatch(text)
    if not unit_match or not any(unit_match.groups()):
        return None
    hours, minutes, seconds = (int(part or 0) for part in unit_match.groups())
    return hours * 3600 + minutes * 60 + seconds


def parse_session_remaining_seconds(page_html: str) -> int | None:
    """Extract the time-left value from a labeled AWING portal table row."""
    parser = _TableTextParser()
    try:
        parser.feed(page_html)
    except Exception:
        return None

    for cells in parser.rows:
        if len(cells) < 2:
            continue
        label = cells[0].casefold()
        if "còn lại" in label or "remaining" in label or "time left" in label:
            return _duration_seconds(cells[1])
    return None


def read_session_remaining_seconds(
    portal_url: str = AWING_SESSION_STATUS_URL,
    timeout: float = 4.0,
) -> int | None:
    """Fetch the local portal status page and return only its session countdown."""
    url = validate_url(portal_url, ALLOWED_PORTAL_HOSTS)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "AWINGAutoConnect/1.1"},
        method="GET",
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        AllowedRedirectHandler(ALLOWED_PORTAL_HOSTS),
    )
    try:
        with opener.open(request, timeout=max(0.5, timeout)) as response:
            raw = response.read(512 * 1024)
            charset = response.headers.get_content_charset()
        if not charset:
            meta = re.search(
                br"<meta[^>]+charset\s*=\s*['\"]?([\w.-]+)", raw[:4096], re.IGNORECASE
            )
            charset = meta.group(1).decode("ascii", errors="ignore") if meta else "utf-8"
        page_html = raw.decode(charset or "utf-8", errors="replace")
        return parse_session_remaining_seconds(page_html)
    except Exception:
        return None


__all__ = [
    "AWING_SESSION_STATUS_URL",
    "parse_session_remaining_seconds",
    "read_session_remaining_seconds",
]
