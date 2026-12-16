# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for AWINGAutoConnect standalone Windows GUI."""

from __future__ import annotations

import os
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

APP_DIR = Path(SPECPATH).resolve()
PROJECT_ROOT = APP_DIR.parent
ICON_PATH = APP_DIR / "icon.ico"

# Collect selenium data files while excluding non-Windows selenium-manager binaries.
_EXCLUDED_PLATFORM_PARTS = ("linux-arm64", "linux-x86_64", "macos")
_raw_selenium_datas = collect_data_files("selenium")
all_datas: list[tuple[str, str]] = []
all_binaries: list[tuple[str, str]] = list(collect_dynamic_libs("selenium"))

for src, dest in _raw_selenium_datas:
    src_norm = src.replace("\\", "/").lower()
    if any(f"/{part}/" in src_norm for part in _EXCLUDED_PLATFORM_PARTS):
        continue
    if src_norm.endswith("/selenium-manager.exe"):
        all_binaries.append((src, dest))
        continue
    all_datas.append((src, dest))

# Ensure Windows selenium-manager.exe is always bundled even if hook layout changes.
if not any(src.lower().endswith("selenium-manager.exe") for src, _ in all_binaries):
    import selenium

    _sm_path = (
        Path(selenium.__file__).resolve().parent
        / "webdriver"
        / "common"
        / "windows"
        / "selenium-manager.exe"
    )
    if not _sm_path.is_file():
        raise FileNotFoundError(f"selenium-manager.exe not found at {_sm_path}")
    all_binaries.append((str(_sm_path), os.path.join("selenium", "webdriver", "common", "windows")))

# Bundle app icon for runtime window/taskbar chrome.
if not ICON_PATH.is_file():
    raise FileNotFoundError(f"App icon not found at {ICON_PATH}")
all_datas.append((str(ICON_PATH), "app"))
# UI page assets (index.html, style.css, app.js) are read from disk at startup.
all_datas.append((str(APP_DIR / "web"), "app/web"))

# Bundle pywebview + Edge WebView2 / pythonnet / clr_loader runtime assets.
hiddenimports: list[str] = [
    "app",
    "app.core",
    "app.security",
    "app.updater",
    "app.release_config",
    "app.web_ui",
    "urllib3",
    *collect_submodules("urllib3"),
    "clr",
    *collect_submodules("selenium.webdriver.edge"),
    *collect_submodules("selenium.webdriver.common"),
]

for _pkg in ("webview", "clr_loader", "pythonnet", "pystray", "PIL"):
    _d, _b, _h = collect_all(_pkg)
    all_datas.extend(_d)
    all_binaries.extend(_b)
    hiddenimports.extend(_h)

a = Analysis(
    [str(APP_DIR / "main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=all_binaries,
    datas=all_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "unittest",
        "test",
        "tkinter",
        "_tkinter",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

# onedir: nothing is unpacked to %TEMP% on each launch and there is no bootloader parent process.
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AWINGAutoConnect",
    icon=str(ICON_PATH),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="AWINGAutoConnect",
)
