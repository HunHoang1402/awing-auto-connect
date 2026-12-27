# AWING Auto-Connect Security Architecture

This document describes the threat model and security controls implemented in `app/security.py`.

## Threat Model

AWING Auto-Connect interacts with an untrusted captive portal over plain HTTP and automates Microsoft Edge on Windows. The security model addresses these threats:

1. **SSRF, Open Redirect, and Scheme Injection:** A tampered configuration or malicious redirect could point the browser or HTTP probe to arbitrary sites, local services, `file://`, or `javascript:` URLs.
2. **Sensitive Data Exposure in Logs:** Captive portal redirects and responses contain device MAC addresses, CHAP handshake parameters (`chap_id`, `chap_challenge`), session identifiers (`sessionId`), and authentication tokens.
3. **Unauthorized Local Control Tampering:** Another user at the workstation could stop the bot, alter configuration, or exit the application while controls are locked.
4. **Configuration Secret Exposure and Corruption:** Plaintext secrets in `config.json` could be read by other accounts, and interrupted writes could corrupt the file.
5. **Unquoted Registry Path Injection:** An unquoted `HKCU\...\Run` entry with spaces in the path could execute an unintended binary at login.
6. **Concurrent Instance Races:** Multiple running instances could spawn conflicting WebDriver sessions or race on configuration writes.
7. **Browser Profile Contamination:** Running captive-portal automation inside the user's primary Edge profile could expose cookies, saved passwords, and sessions.

## Implemented Controls

### 1. Strict URL Allowlist (`validate_url`)
- Permits only `http` and `https` schemes.
- Requires hostnames to match `ALLOWED_PORTAL_HOSTS` (`192.168.200.1`, `v1.awingconnect.vn`, `connect.awing.vn`, `awifi.vn`) or `ALLOWED_CHECK_HOSTS` (`www.msftconnecttest.com`).
- `AllowedRedirectHandler` enforces the same allowlist on every HTTP redirect in `urllib` openers.
- Rejects embedded credentials (`user:pass@host`), backslashes in the authority component, invalid ports, leading/trailing whitespace, newlines, and ASCII/Unicode control characters.
- Raises `ValueError` on any violation.

### 2. Log Redaction (`redact_sensitive`)
- Masks colon-separated, hyphen-separated, and URL-encoded (`%3A`) MAC addresses with `[REDACTED_MAC]`.
- Masks query parameters, key-value pairs, and JSON string values for `chap_id`, `chap_challenge`, `sessionId`, `token` variants, and PIN hash/salt fields with `[REDACTED]`.

### 3. PIN Protection (`hash_pin`, `verify_pin`)
- Derives PIN hashes with `PBKDF2-HMAC-SHA256` using 210,000 iterations and a 16-byte cryptographically random salt (`secrets.token_bytes`).
- Verifies PINs using constant-time `hmac.compare_digest` to prevent timing side-channels.
- Fails closed: if a DPAPI-protected PIN field cannot be decrypted, the stored marker keeps the lock active and rejects all PIN guesses instead of dropping the PIN and unlocking controls. A warning in the log explains that deleting `config.json` resets the PIN.

### 4. Atomic, DPAPI-Protected Configuration (`get_app_dir`, `load_config`, `save_config`)
- Stores application state in `%LOCALAPPDATA%\AWINGAutoConnect\config.json`.
- Encrypts sensitive configuration fields (keys matching `pin`, `secret`, `token`, `password`, `hash`, or `salt`) with Windows DPAPI (`CryptProtectData`, `CRYPTPROTECT_UI_FORBIDDEN`) bound to the current Windows user account.
- Writes updates to a temporary file in the same directory, flushes with `os.fsync`, and swaps atomically with `os.replace`.

### 5. Safe Windows Autostart (`get_autostart`, `set_autostart`)
- Manages only `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\AWINGAutoConnect` (no administrator privileges required).
- Always wraps the executable path (including `sys.executable` in frozen builds) in double quotes and rejects control characters in both the path and `extra_args`.

### 6. Single-Instance Enforcement (`acquire_single_instance_mutex`)
- Creates a session-scoped Windows named mutex (`Local\AWINGAutoConnectMutex`) via `CreateMutexW`.
- Detects `ERROR_ALREADY_EXISTS` (183), closes the duplicate handle cleanly, and returns `None` so duplicate launches exit gracefully.

### 7. Process and Browser Isolation (Integration Contract)
- `app/core.py` validates configured URLs (and HTTP redirects) via `validate_url`/`AllowedRedirectHandler`, redacts logs via `redact_sensitive`, and avoids `shell=True` in all subprocess calls. By default (`fast_login=true`) no Edge process runs in the background; when the HTTP login fails structurally, Edge fallback uses a separate temporary profile and closes immediately afterwards. With `"fast_login": false`, the prewarmed isolated Edge profile is reused while monitoring is active. Stopping the bot closes Edge and removes the profile; the user's primary Edge profile is never opened.
- `app/web_ui.py` enforces PIN verification via `verify_pin` before unlocking, changing settings, starting or stopping a locked bot, triggering an immediate reconnect, restarting to update, or exiting while locked.

### 8. Public Release Updates (`app/updater.py`)
- Embeds a fixed public `OWNER/REPOSITORY` into each release build; the installed app does not accept an environment override for its feed and contains no GitHub credentials.
- Queries only the repository's stable latest release over HTTPS and requires the exact `AWINGAutoConnect-Setup.exe` asset.
- Downloads only over HTTPS from GitHub's release asset hosts, caps the file size, stages it under `%LOCALAPPDATA%`, and compares the SHA-256 with GitHub's release asset digest before enabling installation.
- Runs only the staged verified installer with argument-list process creation and `shell=False`. If the PIN control lock is enabled, restarting to update requires PIN verification.
- The release digest detects transfer or file mismatch. It does not independently prove publisher identity if the GitHub release account is compromised; sign both the application and installer with Authenticode for that stronger guarantee.
