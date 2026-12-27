"""Security primitives, configuration storage, and Windows OS integration."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import winreg
except ImportError:  # pragma: no cover - Windows-only module
    winreg = None  # type: ignore[assignment]

APP_NAME = "AWINGAutoConnect"

ALLOWED_PORTAL_HOSTS: set[str] = {
    "192.168.200.1",
    "v1.awingconnect.vn",
    "connect.awing.vn",
    "awifi.vn",
}
ALLOWED_CHECK_HOSTS: set[str] = {"www.msftconnecttest.com"}

PBKDF2_ITERATIONS = 210_000
SALT_BYTES = 16

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = APP_NAME

ERROR_ALREADY_EXISTS = 183
CRYPTPROTECT_UI_FORBIDDEN = 0x01

_DPAPI_MARKER = "__dpapi__"
# Preserved in place of an undecryptable secret so PIN protection fails closed instead of vanishing.
DPAPI_DECRYPT_FAILED = "__dpapi_decrypt_failed__"
_SENSITIVE_KEY_TOKENS = ("pin", "secret", "token", "password", "hash", "salt")

_MAC_RE = re.compile(
    r"(?i)\b(?:[0-9a-f]{2}(?:[:-]|%3a)){5}[0-9a-f]{2}\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(\b(?:chap[-_]?id|chap[-_]?challenge|session[-_]?id|"
    r"(?:access[-_]?|refresh[-_]?|auth[-_]?|id[-_]?)?token|"
    r"pin[-_]?(?:hash|salt))\s*=\s*)([^&\s\"'#;,}\)]+)"
)
_JSON_SECRET_RE = re.compile(
    r"(?i)([\"']?(?:chap[-_]?id|chap[-_]?challenge|session[-_]?id|"
    r"(?:access[-_]?|refresh[-_]?|auth[-_]?|id[-_]?)?token|"
    r"pin[-_]?(?:hash|salt))[\"']?\s*:\s*[\"'])([^\"']+)([\"'])"
)


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def validate_url(url: str, allowed_hosts: set[str]) -> str:
    """Validate that url uses http/https, has an allowed host, and has no control chars or credentials."""
    if not isinstance(url, str) or not url:
        raise ValueError("URL must be a non-empty string.")

    if url != url.strip():
        raise ValueError("URL must not contain leading or trailing whitespace.")

    for ch in url:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
            raise ValueError("URL contains forbidden control or newline characters.")

    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Disallowed URL scheme: {parsed.scheme!r}")

    if not parsed.netloc:
        raise ValueError("URL must include a hostname.")

    if "\\" in parsed.netloc:
        raise ValueError("URL netloc contains disallowed backslash.")

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("URL must not contain embedded credentials.")

    # Accessing parsed.port validates port syntax and range (0-65535).
    _ = parsed.port

    hostname = (parsed.hostname or "").lower()
    normalized_allowed = {host.strip().lower() for host in allowed_hosts if isinstance(host, str)}
    if not hostname or hostname not in normalized_allowed:
        raise ValueError(f"Host {hostname!r} is not in the allowed host list.")

    return url


def redact_sensitive(text: str) -> str:
    """Mask MAC addresses, chap_id, chap_challenge, sessionId, and token values in text."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)

    redacted = _MAC_RE.sub("[REDACTED_MAC]", text)
    redacted = _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _JSON_SECRET_RE.sub(r"\1[REDACTED]\3", redacted)
    return redacted


def hash_pin(pin: str, salt_hex: str | None = None) -> tuple[str, str]:
    """Derive a PBKDF2-HMAC-SHA256 hash for a PIN.

    Returns:
        Tuple of (salt_hex, hash_hex).
    """
    if not isinstance(pin, str) or not pin:
        raise ValueError("PIN must be a non-empty string.")

    if salt_hex is None:
        salt = secrets.token_bytes(SALT_BYTES)
        salt_hex = salt.hex()
    else:
        if not isinstance(salt_hex, str) or not salt_hex:
            raise ValueError("salt_hex must be a non-empty hexadecimal string.")
        try:
            salt = bytes.fromhex(salt_hex)
        except ValueError as exc:
            raise ValueError("salt_hex is not valid hexadecimal.") from exc
        if not salt:
            raise ValueError("Decoded salt must not be empty.")

    digest = hashlib.pbkdf2_hmac(
        "sha256",
        pin.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return salt_hex, digest.hex()


def verify_pin(pin: str, salt_hex: str, expected_hash_hex: str) -> bool:
    """Verify a PIN against a stored salt and PBKDF2 hash using constant-time comparison."""
    if (
        not isinstance(pin, str)
        or not isinstance(salt_hex, str)
        or not isinstance(expected_hash_hex, str)
        or not pin
        or not salt_hex
        or not expected_hash_hex
    ):
        return False

    try:
        _, computed_hash_hex = hash_pin(pin, salt_hex=salt_hex)
    except ValueError:
        return False

    return hmac.compare_digest(computed_hash_hex.lower(), expected_hash_hex.lower())


def get_app_dir() -> Path:
    """Return %LOCALAPPDATA%\\AWINGAutoConnect, creating the directory if needed."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base_dir = Path(local_app_data)
    else:
        base_dir = Path.home() / "AppData" / "Local"

    app_dir = base_dir / APP_NAME
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def dpapi_protect(data: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI scoped to the current user."""
    if sys.platform != "win32":
        return data

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    if not data:
        return b""

    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = _DATA_BLOB(len(data), buf)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        APP_NAME,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed.")

    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    """Decrypt bytes previously encrypted with Windows DPAPI for the current user."""
    if sys.platform != "win32":
        return data

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    if not data:
        return b""

    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = _DATA_BLOB(len(data), buf)
    out_blob = _DATA_BLOB()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed.")

    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _is_sensitive_key(key: str) -> bool:
    lower = key.lower()
    return any(tok in lower for tok in _SENSITIVE_KEY_TOKENS)


def _protect_value(value: Any) -> dict[str, str]:
    raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
    encrypted = dpapi_protect(raw)
    return {_DPAPI_MARKER: base64.b64encode(encrypted).decode("ascii")}


def _unprotect_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value.keys()) == {_DPAPI_MARKER}:
        encoded = value[_DPAPI_MARKER]
        if not isinstance(encoded, str):
            raise ValueError("Invalid DPAPI payload.")
        raw = dpapi_unprotect(base64.b64decode(encoded.encode("ascii")))
        return json.loads(raw.decode("utf-8"))
    return value


def _protect_config_dict(cfg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in cfg.items():
        if isinstance(key, str) and _is_sensitive_key(key) and value is not None:
            out[key] = _protect_value(value)
        elif isinstance(value, dict):
            out[key] = _protect_config_dict(value)
        else:
            out[key] = value
    return out


def _unprotect_config_dict(cfg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in cfg.items():
        if isinstance(value, dict) and set(value.keys()) == {_DPAPI_MARKER}:
            try:
                out[key] = _unprotect_value(value)
            except Exception:
                # Never drop an undecryptable secret: losing pin_hash/pin_salt would silently
                # disable the PIN lock. Keep a sentinel so verification fails closed.
                out[key] = DPAPI_DECRYPT_FAILED
        elif isinstance(value, dict):
            out[key] = _unprotect_config_dict(value)
        else:
            out[key] = value
    return out


def load_config() -> dict[str, Any]:
    """Load JSON configuration from get_app_dir() / 'config.json' and decrypt DPAPI-protected fields."""
    config_path = get_app_dir() / "config.json"
    if not config_path.exists():
        return {}

    try:
        raw_text = config_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, json.JSONDecodeError):
        return {}

    if not isinstance(data, dict):
        return {}

    return _unprotect_config_dict(data)


def save_config(cfg: dict[str, Any]) -> None:
    """Persist configuration atomically to get_app_dir() / 'config.json' with DPAPI protection for secrets."""
    if not isinstance(cfg, dict):
        raise ValueError("Configuration must be a dictionary.")

    app_dir = get_app_dir()
    config_path = app_dir / "config.json"
    protected = _protect_config_dict(cfg)
    payload = json.dumps(protected, indent=2, ensure_ascii=False)

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(app_dir),
            prefix=".config_",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(payload)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, config_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def get_autostart() -> bool:
    """Check whether AWINGAutoConnect is registered in HKCU Run."""
    if winreg is None:
        return False

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            winreg.KEY_READ,
        ) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return isinstance(value, str) and bool(value.strip())
    except OSError:
        return False


def _reject_control_chars(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string.")
    for ch in value:
        if ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
            raise ValueError(f"{label} contains forbidden control characters.")
    cleaned = value.strip().strip('"')
    if not cleaned:
        raise ValueError(f"{label} must not be empty.")
    return cleaned


def set_autostart(enabled: bool, exe_path: str | None = None, extra_args: str = "") -> None:
    """Enable or disable HKCU Run autostart for AWINGAutoConnect with a quoted executable path."""
    if winreg is None:
        raise OSError("Windows registry is unavailable on this platform.")

    if enabled:
        cleaned = _reject_control_chars(exe_path if exe_path is not None else sys.executable, "exe_path")
        command = f'"{cleaned}"'
        if not getattr(sys, "frozen", False) and exe_path is None:
            command = f"{command} -m app.main"
        if extra_args:
            if not isinstance(extra_args, str):
                raise ValueError("extra_args must be a string.")
            for ch in extra_args:
                if ord(ch) < 0x20 or ord(ch) == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
                    raise ValueError("extra_args contains forbidden control characters.")
            command = f"{command} {extra_args.strip()}".strip()

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            AUTOSTART_REG_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                AUTOSTART_REG_PATH,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
        except FileNotFoundError:
            pass


def acquire_single_instance_mutex(name: str = "Local\\AWINGAutoConnectMutex") -> int | None:
    """Acquire a named Windows mutex.

    Returns:
        Mutex handle (int) on success, or None if another instance already holds it
        (ERROR_ALREADY_EXISTS == 183).
    """
    if not isinstance(name, str) or not name or "\x00" in name:
        raise ValueError("Mutex name must be a non-empty string without NUL characters.")

    if sys.platform != "win32":
        return 1

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, name)
    err = ctypes.get_last_error()
    if not handle:
        raise OSError(err, "CreateMutexW failed.")

    if err == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None

    return int(handle)


def release_single_instance_mutex(handle: int | None) -> None:
    """Release a mutex handle returned by acquire_single_instance_mutex."""
    if not handle or sys.platform != "win32":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle(wintypes.HANDLE(handle))


__all__ = [
    "ALLOWED_PORTAL_HOSTS",
    "ALLOWED_CHECK_HOSTS",
    "APP_NAME",
    "PBKDF2_ITERATIONS",
    "SALT_BYTES",
    "validate_url",
    "redact_sensitive",
    "hash_pin",
    "verify_pin",
    "get_app_dir",
    "dpapi_protect",
    "dpapi_unprotect",
    "load_config",
    "save_config",
    "get_autostart",
    "set_autostart",
    "acquire_single_instance_mutex",
    "release_single_instance_mutex",
]
