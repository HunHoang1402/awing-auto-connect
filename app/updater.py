"""Public GitHub Releases updater for the installed Windows application."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import __version__
from app.job_object import CREATE_BREAKAWAY_FROM_JOB
from app.release_config import GITHUB_RELEASE_REPOSITORY
from app.security import get_app_dir

SETUP_ASSET_NAME = "AWINGAutoConnect-Setup.exe"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
MAX_SETUP_BYTES = 500 * 1024 * 1024
_ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}


class _TrustedGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow release downloads to redirect only to HTTPS GitHub asset hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_DOWNLOAD_HOSTS:
            raise urllib.error.HTTPError(newurl, code, "Untrusted release redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _version_key(value: str) -> tuple[int, ...]:
    text = value.strip().removeprefix("v").removeprefix("V")
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}", text):
        raise ValueError(f"Unsupported version tag: {value}")
    parts = tuple(int(part) for part in text.split("."))
    return parts + (0,) * (4 - len(parts))


def _github_repository(value: str) -> tuple[str, str]:
    match = re.fullmatch(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", value.strip())
    if not match:
        raise ValueError("GitHub release repository must be OWNER/REPOSITORY.")
    return match.group(1), match.group(2)


class UpdateService:
    """Check the public latest release and stage a digest-verified installer."""

    def __init__(
        self,
        *,
        on_log: Callable[[str], None] | None = None,
        repository: str = GITHUB_RELEASE_REPOSITORY,
        enabled: bool | None = None,
        check_interval: int = CHECK_INTERVAL_SECONDS,
    ) -> None:
        self._repository = repository.strip()
        self._on_log = on_log
        self._check_interval = max(60, int(check_interval))
        self._enabled = bool(sys.platform == "win32" and getattr(sys, "frozen", False)) if enabled is None else enabled
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._installer_path: Path | None = None
        self._state: dict[str, Any] = {
            "enabled": self._enabled and bool(self._repository),
            "status": "disabled" if not self._enabled or not self._repository else "checking",
            "current_version": __version__,
            "latest_version": "",
            "message": (
                "Tính năng cập nhật chưa được cấu hình cho bản phát hành này."
                if not self._repository
                else ""
            ),
            "release_url": "",
            "ready": False,
        }

    def start(self) -> None:
        if not self._state["enabled"] or self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name="AWINGUpdateCheck",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def check_now(self) -> dict[str, Any]:
        if not self._state["enabled"]:
            return self.state()
        with self._lock:
            if self._state["ready"]:
                return dict(self._state)
            if self._state["status"] not in {"checking", "downloading"}:
                self._state.update(status="checking", message="Đang kiểm tra bản cập nhật...", ready=False)
        self._wake.set()
        return self.state()

    def installer_path(self) -> Path | None:
        with self._lock:
            path = self._installer_path
            if path is None or not path.is_file() or not self._state["ready"]:
                return None
            return path

    def _set_state(self, **updates: Any) -> None:
        with self._lock:
            self._state.update(updates)

    def _log(self, message: str) -> None:
        callback = self._on_log
        if callback is not None:
            try:
                callback(message)
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._check_and_stage()
            except Exception:
                message = "Không kiểm tra được bản cập nhật."
                self._set_state(status="error", message=message, ready=False)
                self._log(message)
            if self.state()["ready"]:
                self._stop.wait()
                return
            self._wake.wait(self._check_interval)
            self._wake.clear()

    def _check_and_stage(self) -> None:
        owner, repo = _github_repository(self._repository)
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        request = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "AWINGAutoConnect-Updater",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            if response.geturl() != api_url:
                raise ValueError("GitHub API redirected to an unexpected URL.")
            payload = response.read(MAX_RELEASE_JSON_BYTES + 1)
        if len(payload) > MAX_RELEASE_JSON_BYTES:
            raise ValueError("GitHub release metadata is unexpectedly large.")

        release = json.loads(payload.decode("utf-8"))
        if release.get("draft") or release.get("prerelease"):
            raise ValueError("Latest release must be a published stable release.")
        tag = str(release.get("tag_name", ""))
        if _version_key(tag) <= _version_key(__version__):
            self._remove_stale_downloads()
            self._set_state(
                status="current",
                latest_version=tag,
                message="Đang sử dụng phiên bản mới nhất.",
                release_url=str(release.get("html_url", "")),
                ready=False,
            )
            return

        asset = next(
            (
                item
                for item in release.get("assets", [])
                if item.get("name") == SETUP_ASSET_NAME
            ),
            None,
        )
        if not isinstance(asset, dict):
            raise ValueError(f"Release thiếu asset {SETUP_ASSET_NAME}.")
        digest_value = asset.get("digest")
        if not isinstance(digest_value, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest_value):
            raise ValueError("Release asset không có digest SHA-256 hợp lệ.")
        download_url = str(asset.get("browser_download_url", ""))
        parsed = urllib.parse.urlsplit(download_url)
        expected_path = f"/{owner}/{repo}/releases/download/"
        if parsed.scheme != "https" or parsed.hostname != "github.com" or not parsed.path.startswith(expected_path):
            raise ValueError("Release asset URL không thuộc repo GitHub được cấu hình.")

        latest = tag.removeprefix("v").removeprefix("V")
        self._set_state(
            status="downloading",
            latest_version=latest,
            message=f"Đang tải bản cập nhật {latest}...",
            release_url=str(release.get("html_url", "")),
            ready=False,
        )
        installer = self._download_and_verify(download_url, digest_value.split(":", 1)[1])
        with self._lock:
            self._installer_path = installer
            self._state.update(
                status="ready",
                message=f"Bản cập nhật {latest} đã sẵn sàng.",
                ready=True,
            )
        self._log(f"Bản cập nhật {latest} đã tải và kiểm tra SHA-256 thành công.")

    def _remove_stale_downloads(self) -> None:
        """Already on the latest version: any staged installer is obsolete (~57 MB)."""
        update_dir = get_app_dir() / "updates"
        for name in (SETUP_ASSET_NAME, f"{SETUP_ASSET_NAME}.part"):
            try:
                (update_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    def _download_and_verify(self, url: str, expected_sha256: str) -> Path:
        update_dir = get_app_dir() / "updates"
        update_dir.mkdir(parents=True, exist_ok=True)
        final_path = update_dir / SETUP_ASSET_NAME
        partial_path = update_dir / f"{SETUP_ASSET_NAME}.part"
        request = urllib.request.Request(url, headers={"User-Agent": "AWINGAutoConnect-Updater"})
        digest = hashlib.sha256()
        total = 0
        try:
            opener = urllib.request.build_opener(_TrustedGitHubRedirectHandler)
            with opener.open(request, timeout=60) as response, partial_path.open("wb") as output:
                final_host = urllib.parse.urlsplit(response.geturl()).hostname
                if response.status != 200 or final_host not in _ALLOWED_DOWNLOAD_HOSTS:
                    raise ValueError("Download did not come from a trusted GitHub release host.")
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_SETUP_BYTES:
                        raise ValueError("Installer exceeds the maximum allowed size.")
                    output.write(chunk)
                    digest.update(chunk)
                output.flush()
                os.fsync(output.fileno())
            if total == 0 or digest.hexdigest().lower() != expected_sha256.lower():
                raise ValueError("Installer SHA-256 does not match the GitHub release digest.")
            os.replace(partial_path, final_path)
            return final_path
        finally:
            try:
                partial_path.unlink(missing_ok=True)
            except OSError:
                pass


def launch_installer(installer_path: Path) -> None:
    """Launch the staged Inno Setup installer and request its restart handoff."""
    if sys.platform != "win32":
        raise OSError("The installer can only run on Windows.")
    resolved = installer_path.resolve(strict=True)
    update_root = (get_app_dir() / "updates").resolve()
    if resolved.parent != update_root or resolved.name != SETUP_ASSET_NAME or not resolved.is_file():
        raise ValueError("Installer path is outside the verified update cache.")
    flags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | CREATE_BREAKAWAY_FROM_JOB
    )
    subprocess.Popen(
        [
            str(resolved),
            "/SILENT",
            "/SP-",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
            "/AWINGRESTART=1",
        ],
        close_fds=True,
        creationflags=flags,
        shell=False,
        # Setup restarts this onefile app; without the reset the new process inherits our
        # _PYI_* state and looks for this run's _MEI temp folder, which is gone by then.
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )
