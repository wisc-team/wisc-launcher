"""Client and offline-first session manager for Wisc Accounts."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import requests
from requests.adapters import HTTPAdapter

from wisc.core import storage

DEFAULT_WISC_WEB_URL = "https://wisc.is-a.software"
REQUEST_TIMEOUT = (5.0, 10.0)
LAUNCH_TEXTURE_TIMEOUT = (0.7, 1.2)
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_]{3,16}")
# Startup, launch, and Settings share one session. A refresh can rotate both tokens.
_SESSION_LOCK = threading.RLock()
_THREAD_HTTP = threading.local()


def _http_session() -> requests.Session:
    """Return a thread-local Session with keep-alive connection pooling."""
    session = getattr(_THREAD_HTTP, "session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _THREAD_HTTP.session = session
    return session


class WiscAuthError(Exception):
    """Base error for Wisc Account operations."""

    def __init__(self, message: str, code: str = "WISC_AUTH_ERROR", status_code: int = 0):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class WiscNetworkError(WiscAuthError):
    """Raised when the Wisc server cannot be reached."""


class WiscInvalidCredentialsError(WiscAuthError):
    """Raised when login credentials are rejected."""


class WiscUsernameTakenError(WiscAuthError):
    """Raised when a chosen username is already registered."""


class WiscDeviceRevokedError(WiscAuthError):
    """Raised when this PC session was remotely signed out."""

    session_issue = "DEVICE_REVOKED"


class WiscAccountBannedError(WiscAuthError):
    """Raised when the account is suspended."""

    session_issue = "ACCOUNT_BANNED"


class WiscSessionExpiredError(WiscAuthError):
    """Raised when tokens are missing or expired and cannot be refreshed."""

    session_issue = "SESSION_EXPIRED"


def get_wisc_web_url(override: str | None = None) -> str:
    """Resolve and validate the base origin for the Wisc web backend."""
    raw = (override or os.environ.get("WISC_WEB_URL") or os.environ.get("WISC_API_URL") or DEFAULT_WISC_WEB_URL).strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme == "https" and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return f"{parsed.scheme}://{parsed.netloc}"
    raise WiscAuthError("Invalid WISC_WEB_URL configuration.", code="INVALID_CONFIG")


def _device_headers() -> dict[str, str]:
    info = storage.get_or_create_wisc_device_info()
    return {
        "X-Wisc-Device-Id": info["device_id"],
        "X-Wisc-Device-Name": info["device_name"],
        "X-Wisc-Platform": info["platform"],
    }


def _raise_api_error(status_code: int, payload: dict[str, Any] | None, fallback: str) -> None:
    code = str((payload or {}).get("code") or f"HTTP_{status_code}")
    message = str((payload or {}).get("error") or fallback)
    if code == "INVALID_CREDENTIALS" or status_code == 401 and code == "INVALID_PASSWORD":
        raise WiscInvalidCredentialsError(message, code=code, status_code=status_code)
    if code == "USERNAME_TAKEN":
        raise WiscUsernameTakenError(message, code=code, status_code=status_code)
    if code == "DEVICE_REVOKED":
        raise WiscDeviceRevokedError(message, code=code, status_code=status_code)
    if code == "ACCOUNT_BANNED":
        raise WiscAccountBannedError(message, code=code, status_code=status_code)
    if code in ("INVALID_TOKEN", "INVALID_REFRESH_TOKEN", "UNAUTHORIZED", "EXCHANGE_EXPIRED"):
        raise WiscSessionExpiredError(message, code=code, status_code=status_code)
    if status_code >= 500:
        raise WiscNetworkError(message, code=code, status_code=status_code)
    raise WiscAuthError(message, code=code, status_code=status_code)


def _request_json(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    access_token: str | None = None,
    base_url: str | None = None,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = REQUEST_TIMEOUT,
) -> dict[str, Any]:
    origin = get_wisc_web_url(base_url)
    url = f"{origin}/api/wisc{path}"
    headers: dict[str, str] = {
        "Accept": "application/json",
        **_device_headers(),
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if json_body is not None:
        headers["Content-Type"] = "application/json"

    client = session or _http_session()
    try:
        response = client.request(
            method,
            url,
            json=json_body,
            headers=headers,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise WiscNetworkError(f"Could not connect to Wisc server: {exc}", code="NETWORK_UNAVAILABLE") from exc

    try:
        data = response.json() if response.text else {}
    except ValueError as exc:
        if response.status_code >= 500:
            raise WiscNetworkError("Wisc server returned an invalid response.", code="BAD_GATEWAY", status_code=response.status_code) from exc
        raise WiscAuthError("Unexpected response format from Wisc server.", code="INVALID_RESPONSE", status_code=response.status_code) from exc

    if not isinstance(data, dict):
        data = {}

    if not response.ok:
        _raise_api_error(response.status_code, data, f"Wisc request failed (HTTP {response.status_code}).")
    return data


def is_valid_username(username: str) -> bool:
    """Check Minecraft username syntax locally before requesting availability."""
    return USERNAME_PATTERN.fullmatch(username.strip()) is not None


def check_username_available(
    username: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Check whether a Minecraft-rule username is valid and available."""
    if not is_valid_username(username):
        return {
            "valid": False,
            "available": False,
            "reason": "Use 3–16 letters, numbers, or underscores.",
        }
    encoded = urllib.parse.quote(username.strip())
    return _request_json("GET", f"/availability?username={encoded}", base_url=base_url, session=session)


def register(
    email: str,
    password: str,
    username: str,
    skin_model: str = "classic",
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Create a new Wisc Account using email, password, and username."""
    return _request_json(
        "POST",
        "/auth/register",
        json_body={
            "email": email.strip(),
            "password": password,
            "username": username.strip(),
            "skin_model": skin_model,
        },
        base_url=base_url,
        session=session,
    )


def login(
    identifier: str,
    password: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Sign in to a Wisc Account using email or @username and password."""
    clean_id = identifier.strip()
    if not clean_id or not password:
        raise WiscInvalidCredentialsError("Username/email and password cannot be empty.", code="INVALID_CREDENTIALS")
    return _request_json(
        "POST",
        "/auth/login",
        json_body={"identifier": clean_id, "password": password},
        base_url=base_url,
        session=session,
    )


def refresh_session(
    refresh_token: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Exchange a device refresh token for fresh Wisc credentials and profile."""
    if not refresh_token:
        raise WiscSessionExpiredError("Missing refresh token.", code="INVALID_REFRESH_TOKEN")
    return _request_json(
        "POST",
        "/auth/refresh",
        json_body={"refresh_token": refresh_token},
        base_url=base_url,
        session=session,
    )


def fetch_profile(
    access_token: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the latest Wisc Account profile from the server."""
    if not access_token:
        raise WiscSessionExpiredError("Missing access token.", code="UNAUTHORIZED")
    return _request_json("GET", "/me", access_token=access_token, base_url=base_url, session=session)


def update_profile(
    access_token: str,
    *,
    username: str | None = None,
    skin_model: str | None = None,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Update allowed Wisc profile preferences."""
    patch: dict[str, Any] = {}
    if username is not None:
        patch["username"] = username.strip()
    if skin_model is not None:
        patch["skin_model"] = skin_model
    return _request_json(
        "PATCH",
        "/me",
        json_body=patch,
        access_token=access_token,
        base_url=base_url,
        session=session,
    )


def forgot_password(
    email: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Trigger a Wisc Account password reset email."""
    return _request_json(
        "POST",
        "/auth/forgot-password",
        json_body={"email": email.strip()},
        base_url=base_url,
        session=session,
    )


def list_devices(
    access_token: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Return signed-in PCs for this Wisc Account."""
    data = _request_json("GET", "/devices", access_token=access_token, base_url=base_url, session=session)
    devices = data.get("devices")
    return devices if isinstance(devices, list) else []


def revoke_device(
    access_token: str,
    device_row_id: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Remotely sign out another PC session."""
    encoded = urllib.parse.quote(device_row_id.strip())
    return _request_json("DELETE", f"/devices/{encoded}", access_token=access_token, base_url=base_url, session=session)


def logout(
    access_token: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> None:
    """Revoke the current device session on the server."""
    if not access_token:
        return
    try:
        _request_json("POST", "/auth/logout", json_body={}, access_token=access_token, base_url=base_url, session=session)
    except WiscAuthError:
        pass


def delete_account(
    access_token: str,
    password: str | None = None,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Permanently delete the user's Wisc Account and server data."""
    payload: dict[str, Any] = {"confirm": "DELETE"}
    if password:
        payload["password"] = password
    return _request_json("DELETE", "/me", json_body=payload, access_token=access_token, base_url=base_url, session=session)


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _check_oauth_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise WiscAuthError("Google sign-in canceled.", code="OAUTH_CANCELLED")


def login_with_google(
    *,
    timeout: float = 180.0,
    browser_opener: Callable[[str], Any] | None = None,
    cancel_event: threading.Event | None = None,
    select_account: bool = False,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Sign in with Google via browser OAuth + PKCE localhost loopback."""
    _check_oauth_cancelled(cancel_event)
    origin = get_wisc_web_url(base_url)
    code_verifier, code_challenge = _pkce_pair()
    expected_state = secrets.token_hex(16)
    result_box: dict[str, str] = {}
    callback_lock = threading.Lock()
    done_event = threading.Event()

    class _CallbackHandler(BaseHTTPRequestHandler):
        timeout = 1.0

        def do_GET(self):  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            error = (qs.get("error") or [""])[0]

            with callback_lock:
                if result_box or done_event.is_set() or (cancel_event is not None and cancel_event.is_set()):
                    self.send_response(410)
                    self.end_headers()
                    return
                if error:
                    result_box["error"] = error
                    body = f"<h2>Wisc Login Cancelled</h2><p>{html.escape(error)}</p><p>You can close this tab.</p>"
                    status = 400
                elif not code or state != expected_state:
                    result_box["error"] = "Invalid or mismatched OAuth callback state."
                    body = "<h2>Invalid Login State</h2><p>Please retry signing in from Wisc Launcher.</p>"
                    status = 400
                else:
                    result_box["code"] = code
                    body = "<h2>Signed in to Wisc</h2><p>You can close this browser tab and return to Wisc Launcher.</p>"
                    status = 200

            encoded = (
                "<!doctype html><html><body style='background:#0b0d0c;color:#f2f4ef;"
                "font-family:system-ui,sans-serif;padding:40px;text-align:center'>"
                f"{body}</body></html>"
            ).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            except OSError:
                pass
            finally:
                done_event.set()

        def log_message(self, format, *args):  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    deadline = time.monotonic() + timeout

    def _serve_until_done() -> None:
        with server:
            while not done_event.is_set() and not (cancel_event is not None and cancel_event.is_set()):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                server.timeout = min(0.05, remaining)
                server.handle_request()

    thread = threading.Thread(target=_serve_until_done, daemon=True)
    thread.start()
    try:
        params = {
            "mode": "launcher",
            "port": str(port),
            "state": expected_state,
            "challenge": code_challenge,
        }
        if select_account:
            params["prompt"] = "select_account"
        auth_url = f"{origin}/account?{urllib.parse.urlencode(params)}"
        opener = browser_opener or webbrowser.open
        _check_oauth_cancelled(cancel_event)
        if opener(auth_url) is False:
            raise WiscAuthError("Could not open the browser for Google sign-in.", code="BROWSER_UNAVAILABLE")
        thread.join()
    finally:
        done_event.set()
        thread.join()

    _check_oauth_cancelled(cancel_event)
    if "error" in result_box:
        raise WiscAuthError(result_box["error"], code="OAUTH_FAILED")
    if "code" not in result_box:
        raise WiscAuthError("Google sign-in timed out.", code="OAUTH_TIMEOUT")

    payload = _request_json(
        "POST",
        "/auth/exchange",
        json_body={
            "code": result_box["code"],
            "code_verifier": code_verifier,
            "state": expected_state,
        },
        base_url=base_url,
        session=session,
    )
    _check_oauth_cancelled(cancel_event)
    return payload


def build_wisc_account_record(session_payload: dict[str, Any]) -> dict[str, Any]:
    """Convert an auth/profile API response into a Wisc account storage entry."""
    profile = session_payload.get("profile")
    if not isinstance(profile, dict) or not profile.get("id") or not profile.get("username"):
        raise WiscAuthError("Incomplete profile returned by Wisc server.", code="INVALID_PROFILE")

    user_id = str(profile["id"])
    mc_uuid = str(profile.get("mc_uuid") or "").replace("-", "").lower()
    device_info = storage.get_or_create_wisc_device_info()

    record: dict[str, Any] = {
        "id": f"wisc_{user_id}",
        "type": "wisc",
        "user_id": user_id,
        "mc_uuid": mc_uuid,
        "username": str(profile["username"]).strip(),
        "email": str(session_payload.get("email") or ""),
        "skin_model": profile.get("skin_model") if profile.get("skin_model") in ("classic", "slim") else "classic",
        "active_cosmetics": profile.get("active_cosmetics") if isinstance(profile.get("active_cosmetics"), dict) else {},
        "badges": profile.get("badges") if isinstance(profile.get("badges"), list) else [],
        "last_synced_at": time.time(),
        "created_at": time.time(),
        "device_id": device_info["device_id"],
    }
    if isinstance(session_payload.get("access_token"), str) and session_payload["access_token"]:
        record["access_token"] = session_payload["access_token"]
    if isinstance(session_payload.get("refresh_token"), str) and session_payload["refresh_token"]:
        record["refresh_token"] = session_payload["refresh_token"]
    return record


def _save_wisc_login(
    payload: dict[str, Any],
    *,
    set_as_active: bool,
    expected_user_id: str | None = None,
    password_used: bool = False,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    record = build_wisc_account_record(payload)
    if expected_user_id is not None and record["user_id"] != expected_user_id:
        raise WiscAuthError("Sign in with the Wisc account you selected.", code="ACCOUNT_MISMATCH")
    if not record.get("access_token") or not record.get("refresh_token"):
        raise WiscAuthError("Wisc did not return a complete session.", code="INVALID_SESSION")
    record["wisc_session_issue"] = ""
    if password_used:
        record["wisc_password_used"] = True
    with _SESSION_LOCK:
        _check_oauth_cancelled(cancel_event)
        if not storage.add_or_update_account(record, set_as_active=set_as_active):
            raise WiscAuthError("Could not save your Wisc account on this PC.", code="SAVE_FAILED")
        storage.save_wisc_profile_cache(record["user_id"], payload["profile"])
    return record


def sign_in_wisc_password(
    identifier: str,
    password: str,
    *,
    set_as_active: bool = True,
    expected_user_id: str | None = None,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Authenticate and save a Wisc Account locally."""
    payload = login(identifier, password, base_url=base_url, session=session)
    return _save_wisc_login(
        payload, set_as_active=set_as_active, expected_user_id=expected_user_id, password_used=True,
    )


def register_wisc_account(
    email: str,
    password: str,
    username: str,
    *,
    skin_model: str = "classic",
    set_as_active: bool = True,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Register a new Wisc Account and save it locally when a session is issued."""
    payload = register(email, password, username, skin_model=skin_model, base_url=base_url, session=session)
    if payload.get("requires_email_verification"):
        return payload
    record = _save_wisc_login(payload, set_as_active=set_as_active, password_used=True)
    return {"requires_email_verification": False, "account": record}


def sign_in_wisc_google(
    *,
    timeout: float = 180.0,
    browser_opener: Callable[[str], Any] | None = None,
    cancel_event: threading.Event | None = None,
    set_as_active: bool = True,
    expected_user_id: str | None = None,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Authenticate with Google OAuth and save the Wisc Account locally."""
    payload = login_with_google(
        timeout=timeout,
        browser_opener=browser_opener,
        cancel_event=cancel_event,
        select_account=expected_user_id is not None,
        base_url=base_url,
        session=session,
    )
    return _save_wisc_login(
        payload, set_as_active=set_as_active, expected_user_id=expected_user_id, cancel_event=cancel_event,
    )


def _merge_cached_profile(account: dict[str, Any]) -> dict[str, Any]:
    merged = account.copy()
    user_id = str(merged.get("user_id") or "")
    cached = storage.load_wisc_profile_cache(user_id)
    if cached:
        if not merged.get("username") and cached.get("username"):
            merged["username"] = cached["username"]
        if not merged.get("mc_uuid") and cached.get("mc_uuid"):
            merged["mc_uuid"] = cached["mc_uuid"]
        if cached.get("skin_model") in ("classic", "slim"):
            merged.setdefault("skin_model", cached["skin_model"])
        if isinstance(cached.get("active_cosmetics"), dict):
            merged.setdefault("active_cosmetics", cached["active_cosmetics"])
        if isinstance(cached.get("badges"), list):
            merged.setdefault("badges", cached["badges"])
    return merged


def _apply_wisc_profile(account: dict, payload: dict) -> dict:
    profile = payload.get("profile")
    if not isinstance(profile, dict) or not profile.get("id") or not profile.get("username"):
        raise WiscAuthError("Incomplete profile returned by Wisc server.", code="INVALID_PROFILE")
    user_id = str(profile["id"])
    if account.get("user_id") and user_id != account["user_id"]:
        raise WiscAuthError("Wisc returned a different account profile.", code="ACCOUNT_MISMATCH")
    access_token = str(account.get("access_token") or "")
    refresh_token = str(account.get("refresh_token") or "")
    fields = {
        "access_token": payload.get("access_token") or access_token,
        "refresh_token": payload.get("refresh_token") or refresh_token,
        "username": profile["username"],
        "mc_uuid": str(profile.get("mc_uuid") or account.get("mc_uuid") or "").replace("-", "").lower(),
        "email": payload.get("email") or account.get("email"),
        "skin_model": profile.get("skin_model") or account.get("skin_model", "classic"),
        "active_cosmetics": profile.get("active_cosmetics", account.get("active_cosmetics", {})),
        "badges": profile.get("badges", account.get("badges", [])),
        "user_id": user_id,
    }
    if storage.update_wisc_session(str(account.get("id") or ""), access_token or refresh_token, fields):
        storage.save_wisc_profile_cache(user_id, profile)
    return {**account, **fields, "offline_mode": False, "synced": True}


def _offline_wisc_session(account: dict) -> dict:
    if account.get("wisc_session_issue") == "ACCOUNT_BANNED":
        raise WiscAccountBannedError("This Wisc account is suspended.", code="ACCOUNT_BANNED")
    return {**_merge_cached_profile(account), "offline_mode": True, "synced": False}


def _sync_wisc_session(account: dict, *, base_url: str | None, session: requests.Session | None) -> dict:
    if account.get("wisc_session_issue"):
        return _offline_wisc_session(account)
    access_token = str(account.get("access_token") or "")
    refresh_tok = str(account.get("refresh_token") or "")
    account_id = str(account.get("id") or "")

    try:
        if access_token:
            try:
                me_payload = fetch_profile(access_token, base_url=base_url, session=session)
                return _apply_wisc_profile(account, me_payload)
            except WiscSessionExpiredError:
                if not refresh_tok:
                    raise
        if refresh_tok:
            refreshed = refresh_session(refresh_tok, base_url=base_url, session=session)
            return _apply_wisc_profile(account, refreshed)
    except WiscNetworkError:
        pass
    except (WiscDeviceRevokedError, WiscAccountBannedError, WiscSessionExpiredError) as error:
        storage.invalidate_wisc_session(account_id, access_token or refresh_tok, error.session_issue)
        raise
    return _offline_wisc_session(account)


def ensure_wisc_session_for_launch(
    account: dict[str, Any],
    *,
    online_available: bool = True,
    sync_textures: bool = False,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Validate/refresh a Wisc session when online, or fall back to the offline cache."""
    if not online_available:
        return _offline_wisc_session(account)
    with _SESSION_LOCK:
        account_id = str(account.get("id") or "")
        stored = storage.get_wisc_account(account_id, include_credentials=True)
        if stored is None and account.get("credential_id"):
            return _offline_wisc_session(account)
        synced = _sync_wisc_session(stored or account, base_url=base_url, session=session)
        if sync_textures and stored is not None and synced.get("synced"):
            try:
                return _refresh_wisc_texture_cache(
                    synced, base_url=base_url, session=session, timeout=LAUNCH_TEXTURE_TIMEOUT,
                )
            except (WiscAccountBannedError, WiscDeviceRevokedError, WiscSessionExpiredError):
                raise
            except WiscAuthError:
                pass  # Cosmetic sync is optional for launching Minecraft.
        return synced


def _saved_wisc_account(account_id: str) -> dict:
    account = storage.get_wisc_account(account_id, include_credentials=True)
    if account is None:
        raise WiscAuthError("Wisc account not found.", code="NOT_FOUND")
    return account


def _require_wisc_access(account: dict) -> str:
    if account.get("synced") and account.get("access_token"):
        return account["access_token"]
    if account.get("access_token") or account.get("refresh_token"):
        raise WiscNetworkError("Could not connect to Wisc. Try again when you’re online.")
    raise WiscSessionExpiredError("Sign in again from Settings → Accounts.", code="UNAUTHORIZED")


def _friends_session(token: str, user: str) -> tuple[str, str, str] | None:
    # Only connect to the hosted project that issued this account's existing session.
    try:
        _, encoded, _ = token.split('.')
        claims = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        issuer = re.fullmatch(r'https://([a-z0-9]{20}\.supabase\.co)/auth/v1', str(claims.get('iss')))
        if issuer and user and claims.get('sub') == user:
            return issuer[1], user, token
    except (ValueError, UnicodeError, AttributeError):
        pass
    return None


def friends_request(account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Use the saved session directly for heartbeats. Refresh only on expiry."""
    account = _saved_wisc_account(account_id)
    if account.get("wisc_session_issue"):
        raise WiscSessionExpiredError("Sign in again to use Friends.")

    def post(token: str) -> dict[str, Any]:
        result = _request_json("POST", "/friends", access_token=token, json_body=payload, timeout=(3, 7))
        if payload["action"] == "typing" and result.get("ok"):
            return {}
        compact = payload.get("compact") and result.get("people") is None
        if (not result.get("ok") or not (compact or isinstance(result.get("people"), list))
                or not isinstance(result.get("messages"), list)
                or result.get("status") not in ("online", "away", "invisible")):
            raise WiscNetworkError("Friends is unavailable.")
        result.pop("_session", None)
        if session := _friends_session(token, account.get("user_id", "")):
            result["_session"] = session
        return result

    if token := account.get("access_token"):
        try:
            return post(token)
        except WiscSessionExpiredError:
            pass
    synced = ensure_wisc_session_for_launch(account)
    return post(_require_wisc_access(synced))


def _requires_deletion_password(account: dict) -> bool:
    """Use the authenticated session's provider claims as a hint for the form."""
    if account.get("wisc_password_used"):
        return True
    try:
        _, payload, _ = account.get("access_token", "").split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, UnicodeError):
        return True
    if not isinstance(claims, dict):
        return True
    methods = claims.get("amr")
    if isinstance(methods, list) and any(
        isinstance(method, dict) and method.get("method") == "password" for method in methods
    ):
        return True
    metadata = claims.get("app_metadata")
    return not (isinstance(metadata, dict) and metadata.get("providers") == ["google"])


def get_wisc_account_details(
    account_id: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Get current profile metadata and signed-in devices for Settings."""
    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=base_url, session=session)
        online = bool(account["synced"] and account.get("access_token"))
        devices = []
        if online:
            try:
                devices = list_devices(account["access_token"], base_url=base_url, session=session)
            except WiscNetworkError:
                online = False
        return {
            "account": storage.get_wisc_account(account_id),
            "online": online,
            "password_required": _requires_deletion_password(account),
            "devices": devices,
        }


def set_wisc_skin_model(account_id: str, skin_model: str) -> dict[str, Any]:
    """Update the selected Wisc profile and its local cache."""
    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=None, session=None)
        payload = update_profile(_require_wisc_access(account), skin_model=skin_model)
        _apply_wisc_profile(account, payload)
        return storage.get_wisc_account(account_id) or {}


def _wisc_texture_hash(texture: dict) -> str:
    digest = texture.get("sha256")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise WiscAuthError("Wisc returned an invalid texture.", code="INVALID_TEXTURE")
    return digest


def _download_wisc_texture(
    texture: dict, kind: str, digest: str, base_url: str | None,
    *, timeout: tuple[float, float] = REQUEST_TIMEOUT,
) -> bytes:
    from wisc.services.skins import MAX_WISC_TEXTURE_BYTES, decode_wisc_texture

    origin = get_wisc_web_url(base_url)
    address = texture.get("url")
    if not isinstance(address, str) or not address:
        raise WiscAuthError(f"Wisc did not provide a download for your {kind}.", code="INVALID_TEXTURE")
    try:
        url = urllib.parse.urljoin(f"{origin}/", address)
        parsed = urllib.parse.urlsplit(url)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or (parsed.scheme != "https" and f"{parsed.scheme}://{parsed.netloc}" != origin)):
            raise ValueError("Invalid texture URL.")
        data = bytearray()
        with requests.get(url, stream=True, timeout=timeout, allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError("Texture download failed.")
            for chunk in response.iter_content(16 * 1024):
                data.extend(chunk)
                if len(data) > MAX_WISC_TEXTURE_BYTES:
                    raise ValueError("Texture download is too large.")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Texture checksum did not match.")
        result = bytes(data)
        decode_wisc_texture(kind, result)
        return result
    except (requests.RequestException, ValueError) as error:
        raise WiscAuthError(f"Could not download your Wisc {kind}. Try refreshing again.",
                            code="TEXTURE_DOWNLOAD_FAILED") from error


def _write_wisc_texture(user_id: str, kind: str, data: bytes) -> None:
    target = storage.get_wisc_cache_dir(user_id) / f"{kind}.png"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _texture_profile(account: dict, payload: dict) -> dict:
    profile = payload.get("profile")
    if not isinstance(profile, dict) or profile.get("id") != account.get("user_id") or not profile.get("username"):
        raise WiscAuthError("Wisc did not return your texture profile.", code="INVALID_PROFILE")
    return profile


def _wisc_texture_cache_snapshot(account: dict) -> dict:
    """Describe the actual cached files, including accounts with default cosmetics."""
    from wisc.services.skins import MAX_WISC_TEXTURE_BYTES

    cache = storage.get_wisc_cache_dir(account["user_id"], create=False)
    snapshot = {"skin_model": account.get("skin_model", "classic")}
    for kind in ("skin", "cape"):
        path = cache / f"{kind}.png"
        if not path.exists():
            snapshot[kind] = None
            continue
        with path.open("rb") as file:
            data = file.read(MAX_WISC_TEXTURE_BYTES + 1)
        if len(data) > MAX_WISC_TEXTURE_BYTES:
            raise ValueError("Invalid cached texture size.")
        snapshot[kind] = hashlib.sha256(data).hexdigest()
    return snapshot


def _wisc_texture_cache_is_fresh(account: dict) -> bool:
    try:
        marker = storage.get_wisc_cache_dir(account["user_id"], create=False) / "textures.json"
        metadata = json.loads(marker.read_text(encoding="utf-8"))
        age = time.time() - metadata["checked_at"]
        return 0 <= age < 3600 and metadata["snapshot"] == _wisc_texture_cache_snapshot(account)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def refresh_wisc_textures(
    account_id: str, *, force_refresh: bool = True,
    base_url: str | None = None, session: requests.Session | None = None,
) -> None:
    """Refresh the saved skin and cape for an account, preserving cached files on download errors."""
    # Automatic preview refreshes must not wait behind startup session validation
    # when the last successful texture check is still fresh.
    if not force_refresh:
        account = storage.get_wisc_account(account_id)
        if account is not None and _wisc_texture_cache_is_fresh(account):
            return
    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=base_url, session=session)
        _refresh_wisc_texture_cache(account, base_url=base_url, session=session)


def _refresh_wisc_texture_cache(
    account: dict, *, base_url: str | None, session: requests.Session | None,
    timeout: tuple[float, float] = REQUEST_TIMEOUT,
    payload: dict | None = None,
) -> dict:
    from wisc.services.skins import MAX_WISC_TEXTURE_BYTES, get_wisc_texture_path

    if payload is None:
        payload = _request_json("GET", "/textures", access_token=_require_wisc_access(account),
                                base_url=base_url, session=session, timeout=timeout)
    profile = _texture_profile(account, payload)
    textures = payload.get("textures")
    if not isinstance(textures, list):
        raise WiscAuthError("Wisc returned an invalid texture list.", code="INVALID_TEXTURE")
    active = {"skin": profile.get("active_skin_id"), "cape": payload.get("active_cape_id")}
    updates: dict[str, bytes | None] = {}
    for kind, texture_id in active.items():
        if not texture_id:
            updates[kind] = None
            continue
        texture = next((row for row in textures if isinstance(row, dict)
                        and row.get("id") == texture_id and row.get("kind") == kind), None)
        if texture is None:
            raise WiscAuthError(f"Wisc did not return your active {kind}.", code="INVALID_TEXTURE")
        digest = _wisc_texture_hash(texture)
        path = get_wisc_texture_path(account, kind)
        if path is not None:
            try:
                with path.open("rb") as file:
                    if hashlib.sha256(file.read(MAX_WISC_TEXTURE_BYTES + 1)).hexdigest() == digest:
                        continue
            except OSError:
                pass
        updates[kind] = _download_wisc_texture(texture, kind, digest, base_url, timeout=timeout)

    user_id = account["user_id"]
    cache_dir = storage.get_wisc_cache_dir(user_id, create=False)
    try:
        for kind, data in updates.items():
            if data is None:
                (cache_dir / f"{kind}.png").unlink(missing_ok=True)
            else:
                _write_wisc_texture(user_id, kind, data)
    except OSError as error:
        raise WiscAuthError("Could not update your textures on this PC.", code="TEXTURE_CACHE_FAILED") from error
    updated = _apply_wisc_profile(account, payload)
    # Timestamp successful checks, even when the server reports unchanged textures.
    # A failed check leaves the previous timestamp intact so the next open retries.
    temporary = None
    try:
        metadata = {"checked_at": time.time(), "snapshot": _wisc_texture_cache_snapshot(updated)}
        target = storage.get_wisc_cache_dir(user_id) / "textures.json"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(metadata, file)
        temporary.replace(target)
    except (OSError, ValueError):
        pass  # Freshness metadata is optional; the textures are already saved.
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return updated


def upload_wisc_texture(
    account_id: str, kind: str, path: Path, *, model: str | None = None,
    base_url: str | None = None, session: requests.Session | None = None,
) -> None:
    """Upload a validated PNG and cache the active texture for offline play."""
    from wisc.services.skins import read_wisc_texture

    if kind not in ("skin", "cape") or (kind == "skin" and model not in ("classic", "slim")):
        raise ValueError("Choose a valid texture and skin model.")
    try:
        data, _ = read_wisc_texture(kind, path)
    except OSError as error:
        raise ValueError(f"Could not read the selected {kind} PNG.") from error
    body = {"kind": kind, "image": base64.b64encode(data).decode("ascii")}
    if kind == "skin":
        body["model"] = model

    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=base_url, session=session)
        payload = _request_json("POST", "/textures", json_body=body, access_token=_require_wisc_access(account),
                                base_url=base_url, session=session)
        try:
            profile = _texture_profile(account, payload)
            texture = payload.get("texture")
            active_id = profile.get("active_skin_id") if kind == "skin" else payload.get("active_cape_id")
            if not active_id or not isinstance(texture, dict) or texture.get("kind") != kind or texture.get("id") != active_id:
                raise WiscAuthError("Wisc returned an invalid texture.", code="INVALID_TEXTURE")
            digest = _wisc_texture_hash(texture)
            if hashlib.sha256(data).hexdigest() != digest:
                data = _download_wisc_texture(texture, kind, digest, base_url)
            _write_wisc_texture(account["user_id"], kind, data)
            _apply_wisc_profile(account, payload)
        except (OSError, WiscAuthError) as error:
            raise WiscAuthError(f"{kind.capitalize()} uploaded. Refresh textures to update this PC.",
                                code="TEXTURE_CACHE_FAILED") from error


def sign_out_wisc_device(account_id: str, device_row_id: str) -> None:
    """Revoke a remote PC using the latest saved session."""
    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=None, session=None)
        revoke_device(_require_wisc_access(account), device_row_id)


def sign_out_wisc_account(
    account_id: str,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> bool:
    """Sign out remotely (best-effort) and remove the local Wisc Account."""
    with _SESSION_LOCK:
        target = storage.get_wisc_account(account_id, include_credentials=True)
        if target is None:
            return False
        try:
            synced = _sync_wisc_session(target, base_url=base_url, session=session)
            if synced["synced"]:
                logout(synced["access_token"], base_url=base_url, session=session)
        except WiscAuthError:
            pass
        if not storage.remove_account(account_id):
            return False
        storage.clear_wisc_profile_cache(str(target.get("user_id") or ""))
        return True


def delete_wisc_account(
    account_id: str,
    password: str | None = None,
    *,
    base_url: str | None = None,
    session: requests.Session | None = None,
) -> bool:
    """Delete a Wisc Account on the server and wipe its local credentials and cache."""
    with _SESSION_LOCK:
        account = _sync_wisc_session(_saved_wisc_account(account_id), base_url=base_url, session=session)
        delete_account(_require_wisc_access(account), password=password, base_url=base_url, session=session)
        if not storage.remove_account(account_id):
            return False
        storage.clear_wisc_profile_cache(str(account.get("user_id") or ""))
        return True
