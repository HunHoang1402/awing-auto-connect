"""Version and runtime details displayed in the About dialog (VS Code style)."""

from __future__ import annotations

import importlib.metadata
import platform
import sys

from app import __version__

try:
    from app._build_info import BUILD_DATE, BUILD_ID  # pyright: ignore[reportMissingImports]
except ImportError:  # source runs have no generated build info
    BUILD_ID = BUILD_DATE = ""

APP_NAME = "AWING Auto-Connect"

_EDGE_CLIENT = "{56EB18F8-B008-4CBD-B6D2-8C97FE7E9062}"
_WEBVIEW2_CLIENT = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_ARCH = {"AMD64": "x64", "ARM64": "arm64", "x86": "ia32"}


def _edge_client_version(client_guid: str) -> str:
    """Read an installed Edge component version from the EdgeUpdate registry keys."""
    if sys.platform != "win32":
        return "n/a"
    import winreg

    subkey = rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{client_guid}"
    for hive, path in (
        (
            winreg.HKEY_LOCAL_MACHINE,
            rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{client_guid}",
        ),
        (winreg.HKEY_LOCAL_MACHINE, subkey),
        (winreg.HKEY_CURRENT_USER, subkey),
    ):
        try:
            with winreg.OpenKey(hive, path) as key:
                return str(winreg.QueryValueEx(key, "pv")[0])
        except OSError:
            continue
    return "n/a"


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "n/a"


def _os_details() -> str:
    machine = platform.machine()
    arch = _ARCH.get(machine, machine.lower())
    if sys.platform == "win32":
        return f"Windows_NT {arch} {platform.version()}"
    return f"{platform.system() or sys.platform} {arch} {platform.release()}".strip()


def get_about_details() -> list[tuple[str, str]]:
    """Return version and runtime details without relying on build-only metadata."""
    frozen = bool(getattr(sys, "frozen", False))
    return [
        ("Version", f"{__version__} ({'user setup' if frozen else 'source'})"),
        ("Build", BUILD_ID or "n/a (source)"),
        ("Date", BUILD_DATE or "n/a (source)"),
        ("Edge", _edge_client_version(_EDGE_CLIENT)),
        ("WebView2", _edge_client_version(_WEBVIEW2_CLIENT)),
        ("Selenium", _package_version("selenium")),
        ("pywebview", _package_version("pywebview")),
        ("Python", platform.python_version()),
        ("OS", _os_details()),
    ]


def format_about_text() -> str:
    return "\n".join(f"{key}: {value}" for key, value in get_about_details())
