import hashlib
import http.client
import io
import json
import urllib.error
import urllib.request

import pytest

from app import updater
from app.job_object import CREATE_BREAKAWAY_FROM_JOB
from app.security import get_app_dir

REPO = "owner/repo"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DL_URL = f"https://github.com/{REPO}/releases/download/v9.0.0/{updater.SETUP_ASSET_NAME}"
PAYLOAD = b"fake-installer-bytes"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
_HDRS = http.client.HTTPMessage()


def _release(tag="v9.0.0", digest=f"sha256:{SHA}", url=DL_URL, **extra):
    asset = {"name": updater.SETUP_ASSET_NAME, "digest": digest, "browser_download_url": url}
    return {"tag_name": tag, "html_url": "https://x/r", "assets": [asset], **extra}


class _Resp:
    def __init__(self, body=b"", url="", status=200):
        self._b, self._url, self.status = body, url, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def geturl(self):
        return self._url

    def read(self, n=-1):
        data, self._b = (self._b, b"") if n < 0 else (self._b[:n], self._b[n:])
        return data


def _service():
    return updater.UpdateService(repository=REPO, enabled=True)


def _serve(monkeypatch, release, *, api_url=API_URL, dl_body=PAYLOAD, dl_url=DL_URL):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: _Resp(json.dumps(release).encode(), api_url),
    )

    class _Opener:
        def open(self, req, timeout=0):
            return _Resp(dl_body, dl_url)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *h: _Opener())


# --- pure helpers ---------------------------------------------------------


def test_version_key_orders_and_pads():
    assert updater._version_key("v1.2.10") > updater._version_key("1.2.9")
    assert updater._version_key("1.2") == (1, 2, 0, 0)
    for bad in ("latest", "1", "1.2.3-beta", "1.2.3.4.5"):
        with pytest.raises(ValueError):
            updater._version_key(bad)


def test_github_repository_validation():
    assert updater._github_repository(" a/b ") == ("a", "b")
    for bad in ("a", "a/b/c", "a/b?x", ""):
        with pytest.raises(ValueError):
            updater._github_repository(bad)


def test_redirect_handler_allows_only_https_github_hosts():
    h = updater._TrustedGitHubRedirectHandler()
    req = urllib.request.Request(DL_URL)
    for bad in ("http://github.com/x", "https://evil.example/x", "https://github.com.evil.io/x"):
        with pytest.raises(urllib.error.HTTPError):
            h.redirect_request(req, io.BytesIO(), 302, "Found", _HDRS, bad)
    ok = h.redirect_request(
        req, io.BytesIO(), 302, "Found", _HDRS, "https://release-assets.githubusercontent.com/x"
    )
    assert ok is not None


# --- service state --------------------------------------------------------


def test_disabled_service_does_not_start_or_check():
    svc = updater.UpdateService(repository=REPO, enabled=False)
    assert svc.state()["status"] == "disabled"
    svc.start()
    assert svc._thread is None
    assert svc.check_now()["status"] == "disabled"


def test_missing_repository_disables_service():
    svc = updater.UpdateService(repository="", enabled=True)
    assert svc.state()["enabled"] is False


# --- check and stage ------------------------------------------------------


def test_newer_release_is_downloaded_verified_and_staged(monkeypatch):
    _serve(monkeypatch, _release())
    svc = _service()
    svc._check_and_stage()
    state = svc.state()
    assert state["status"] == "ready" and state["ready"] and state["latest_version"] == "9.0.0"
    path = svc.installer_path()
    assert path is not None
    assert path == get_app_dir() / "updates" / updater.SETUP_ASSET_NAME
    assert path.read_bytes() == PAYLOAD
    assert not (path.parent / f"{updater.SETUP_ASSET_NAME}.part").exists()


def test_same_or_older_version_is_current(monkeypatch):
    _serve(monkeypatch, _release(tag=f"v{updater.__version__}"))
    svc = _service()
    svc._check_and_stage()
    assert svc.state()["status"] == "current" and not svc.state()["ready"]
    assert svc.installer_path() is None


def test_current_version_removes_stale_installer_and_part(monkeypatch):
    update_dir = get_app_dir() / "updates"
    update_dir.mkdir(parents=True)
    keep = update_dir / "other.txt"
    keep.write_text("x")
    (update_dir / updater.SETUP_ASSET_NAME).write_bytes(b"old")
    (update_dir / f"{updater.SETUP_ASSET_NAME}.part").write_bytes(b"half")
    _serve(monkeypatch, _release(tag=f"v{updater.__version__}"))
    _service()._check_and_stage()
    assert [p.name for p in update_dir.iterdir()] == ["other.txt"]


def test_sha_mismatch_rejects_and_leaves_nothing(monkeypatch):
    _serve(monkeypatch, _release(), dl_body=b"tampered")
    svc = _service()
    with pytest.raises(ValueError, match="SHA-256"):
        svc._check_and_stage()
    assert not svc.state()["ready"]
    assert list((get_app_dir() / "updates").iterdir()) == []


def test_empty_download_rejected(monkeypatch):
    _serve(monkeypatch, _release(), dl_body=b"")
    with pytest.raises(ValueError):
        _service()._check_and_stage()


@pytest.mark.parametrize(
    "release",
    [
        _release(draft=True),
        _release(prerelease=True),
        _release(digest="sha256:abc"),
        _release(digest="md5:" + "0" * 32),
        _release(url=f"http://github.com/{REPO}/releases/download/v9/x.exe"),
        _release(url=f"https://evil.example/{REPO}/releases/download/v9/x.exe"),
        _release(url="https://github.com/other/repo/releases/download/v9/x.exe"),
        {"tag_name": "v9.0.0", "assets": []},
        _release(tag="nightly"),
    ],
)
def test_bad_release_metadata_rejected(monkeypatch, release):
    _serve(monkeypatch, release)
    svc = _service()
    with pytest.raises(ValueError):
        svc._check_and_stage()
    assert not svc.state()["ready"]


def test_api_redirect_to_other_url_rejected(monkeypatch):
    _serve(monkeypatch, _release(), api_url="https://evil.example/x")
    with pytest.raises(ValueError, match="redirected"):
        _service()._check_and_stage()


def test_download_from_untrusted_final_host_rejected(monkeypatch):
    _serve(monkeypatch, _release(), dl_url="https://evil.example/x.exe")
    with pytest.raises(ValueError, match="trusted"):
        _service()._check_and_stage()


def test_oversized_download_rejected(monkeypatch):
    _serve(monkeypatch, _release())
    monkeypatch.setattr(updater, "MAX_SETUP_BYTES", 5)
    with pytest.raises(ValueError, match="maximum"):
        _service()._check_and_stage()


def test_oversized_release_json_rejected(monkeypatch):
    _serve(monkeypatch, _release())
    monkeypatch.setattr(updater, "MAX_RELEASE_JSON_BYTES", 10)
    with pytest.raises(ValueError, match="large"):
        _service()._check_and_stage()


def test_run_loop_reports_error_and_logs(monkeypatch):
    def boom(req, timeout=0):
        raise OSError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    logs = []
    svc = updater.UpdateService(repository=REPO, enabled=True, on_log=logs.append)
    svc._wake.set()  # the wait after the failed pass returns at once

    def stop_after_log(message: str) -> None:
        logs.append(message)
        svc._stop.set()  # end the loop after one pass

    svc._on_log = stop_after_log
    svc._run()
    assert svc.state()["status"] == "error" and logs


def test_installer_path_none_when_file_removed(monkeypatch):
    _serve(monkeypatch, _release())
    svc = _service()
    svc._check_and_stage()
    path = svc.installer_path()
    assert path is not None
    path.unlink()
    assert svc.installer_path() is None


# --- launch_installer -----------------------------------------------------


def test_launch_installer_refuses_path_outside_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", "win32")
    rogue = tmp_path / updater.SETUP_ASSET_NAME
    rogue.write_bytes(b"x")
    popen = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: popen.append(a))
    with pytest.raises(ValueError, match="outside"):
        updater.launch_installer(rogue)
    assert popen == []


def test_launch_installer_runs_silent_from_cache(monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", "win32")
    cache = get_app_dir() / "updates"
    cache.mkdir(parents=True, exist_ok=True)
    exe = cache / updater.SETUP_ASSET_NAME
    exe.write_bytes(b"x")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **k: calls.append((args, k)))
    updater.launch_installer(exe)
    args, kwargs = calls[0]
    assert args[0] == str(exe.resolve()) and "/SILENT" in args and "/AWINGRESTART=1" in args
    assert kwargs["shell"] is False
    assert kwargs["creationflags"] & CREATE_BREAKAWAY_FROM_JOB
    assert kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_launch_installer_not_on_non_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(updater.sys, "platform", "linux")
    with pytest.raises(OSError):
        updater.launch_installer(tmp_path / "x.exe")
