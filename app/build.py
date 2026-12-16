"""Build script for packaging AWINGAutoConnect into a standalone Windows .exe."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
SPEC_FILE = APP_DIR / "AWINGAutoConnect.spec"
ENTRY_FILE = APP_DIR / "main.py"
INSTALLER_FILE = PROJECT_ROOT / "installer" / "AWINGAutoConnect.iss"
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_WORK_DIR = PROJECT_ROOT / "build" / "pyinstaller"
EXE_NAME = "AWINGAutoConnect.exe"
APP_DIST_DIR = DIST_DIR / "AWINGAutoConnect"  # onedir output: exe + _internal
EXE_PATH = APP_DIST_DIR / EXE_NAME
SHA256_PATH = DIST_DIR / f"{EXE_NAME}.sha256"
SETUP_NAME = "AWINGAutoConnect-Setup.exe"
SETUP_PATH = DIST_DIR / SETUP_NAME
SETUP_SHA256_PATH = DIST_DIR / f"{SETUP_NAME}.sha256"
GENERATED_RELEASE_CONFIG = APP_DIR / "_release_config.py"
GENERATED_BUILD_INFO = APP_DIR / "_build_info.py"


def _release_settings() -> tuple[str, str]:
    """Read version and public updater repository from the application config."""
    sys.path.insert(0, str(PROJECT_ROOT))
    from app import __version__
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", __version__):
        raise ValueError(f"Unsupported application version: {__version__}")
    repository = os.environ.get("AWING_GITHUB_RELEASE_REPOSITORY", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError(
            "Set AWING_GITHUB_RELEASE_REPOSITORY to the public releases repo "
            "(OWNER/REPOSITORY) before building a distributable release."
        )
    return __version__, repository


def compute_build_id() -> str:
    """Short SHA-256 over the application sources (generated files excluded)."""
    hasher = hashlib.sha256()
    for path in sorted(APP_DIR.glob("*.py")):
        if path.name not in {GENERATED_BUILD_INFO.name, GENERATED_RELEASE_CONFIG.name}:
            hasher.update(path.name.encode())
            hasher.update(path.read_bytes())
    return hasher.hexdigest()[:12]


def compute_sha256(file_path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def write_sha256_file(exe_path: Path = EXE_PATH, sha_path: Path = SHA256_PATH) -> str:
    """Write a standard sha256sum file for the built executable."""
    digest = compute_sha256(exe_path)
    sha_path.write_text(f"{digest}  {exe_path.name}\n", encoding="utf-8")
    return digest


def build_installer() -> Path:
    """Compile the per-user Inno Setup installer for the configured public repo."""
    version, _repository = _release_settings()
    compiler = os.environ.get("ISCC") or shutil.which("ISCC.exe") or shutil.which("ISCC")
    if not compiler:
        candidates = (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Inno Setup 7"
            / "ISCC.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            / "Inno Setup 7"
            / "ISCC.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            / "Inno Setup 6"
            / "ISCC.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Inno Setup 6"
            / "ISCC.exe",
        )
        compiler_path = next((item for item in candidates if item.is_file()), None)
        if compiler_path is None:
            raise RuntimeError(
                "Inno Setup 6 compiler (ISCC.exe) was not found. Install Inno Setup 6 "
                "or set ISCC to the full path of ISCC.exe."
            )
        compiler = str(compiler_path)
    if not INSTALLER_FILE.is_file():
        raise FileNotFoundError(f"Installer script not found: {INSTALLER_FILE}")

    subprocess.run(
        [compiler, f"/DAppVersion={version}", str(INSTALLER_FILE)],
        cwd=str(INSTALLER_FILE.parent),
        check=True,
    )
    if not SETUP_PATH.is_file():
        raise FileNotFoundError(f"Expected installer not found: {SETUP_PATH}")
    digest = write_sha256_file(SETUP_PATH, SETUP_SHA256_PATH)
    print(f"Built installer: {SETUP_PATH}")
    print(f"SHA-256: {digest} -> {SETUP_SHA256_PATH}")
    return SETUP_PATH


def build_exe(clean: bool = True) -> Path:
    """Run PyInstaller using AWINGAutoConnect.spec and generate its SHA-256 checksum."""
    if importlib.util.find_spec("PyInstaller") is None:
        raise RuntimeError(
            "PyInstaller is not installed. Run `python -m pip install pyinstaller`."
        )
    if not SPEC_FILE.is_file():
        raise FileNotFoundError(f"Spec file not found: {SPEC_FILE}")
    if not ENTRY_FILE.is_file():
        raise FileNotFoundError(f"Entrypoint not found: {ENTRY_FILE}")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    BUILD_WORK_DIR.mkdir(parents=True, exist_ok=True)

    _version, repository = _release_settings()
    GENERATED_RELEASE_CONFIG.write_text(
        f"GITHUB_RELEASE_REPOSITORY = {repository!r}\n",
        encoding="utf-8",
    )
    GENERATED_BUILD_INFO.write_text(
        f"BUILD_ID = {compute_build_id()!r}\n"
        f"BUILD_DATE = {datetime.now().astimezone().isoformat(timespec='seconds')!r}\n",
        encoding="utf-8",
    )
    try:
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--distpath",
            str(DIST_DIR),
            "--workpath",
            str(BUILD_WORK_DIR),
        ]
        if clean:
            cmd.append("--clean")
        cmd.append(str(SPEC_FILE))

        subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=True)

        if not EXE_PATH.is_file():
            raise FileNotFoundError(f"Expected output executable not found: {EXE_PATH}")

        digest = write_sha256_file(EXE_PATH, SHA256_PATH)
        size_mb = EXE_PATH.stat().st_size / (1024 * 1024)
        print(f"Built: {EXE_PATH} ({size_mb:.2f} MiB)")
        print(f"SHA-256: {digest} -> {SHA256_PATH}")
        build_installer()
        return EXE_PATH
    finally:
        GENERATED_RELEASE_CONFIG.unlink(missing_ok=True)
        GENERATED_BUILD_INFO.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build standalone AWINGAutoConnect.exe with PyInstaller."
    )
    parser.add_argument(
        "--no-clean",
        action="store_true",
        help="Reuse existing PyInstaller build cache instead of cleaning first.",
    )
    args = parser.parse_args(argv)
    build_exe(clean=not args.no_clean)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
