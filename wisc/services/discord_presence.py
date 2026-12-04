"""Optional Discord Rich Presence, isolated from the launcher's UI event loop."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image
import requests

try:
    from pypresence import AioPresence
    from pypresence.exceptions import ServerError
except ImportError:
    AioPresence = None

    class ServerError(Exception):
        pass


# Public Discord application ID (not a token). Set this for release builds.
# The environment override is useful when testing another Discord application.
DISCORD_APPLICATION_ID = "1559999125200568320"
DISCORD_LOGO = (
    "https://raw.githubusercontent.com/wisc-launcher/wisc/"
    "main/.assets/icons/wisc.png"
)
WISC_PROJECT_URL = "https://github.com/wisc-launcher/wisc"
UPDATE_INTERVAL = 4.0
PRIORITY_UPDATE_INTERVAL = 1.0
RECONNECT_INTERVAL = 15.0
RECONNECT_BACKOFF = (3.0, 5.0, 10.0, 15.0)
HEARTBEAT_INTERVAL = 30.0
IPC_TIMEOUT = 5.0
POLL_INTERVAL = 0.5
PORTRAIT_RETRY_INTERVAL = 300.0
PORTRAIT_RETRY_BACKOFF = (15.0, 60.0, 300.0)

PAGE_DETAILS = {
    "home": "On the home screen",
    "library": "Browsing the library",
    "skins": "Browsing skins",
    "mods": "Browsing mods",
    "settings": "Adjusting settings",
    "accounts": "Managing accounts",
    "login": "Signing in",
    "new_profile": "Creating a profile",
    "profile_editor": "Editing a profile",
    "update_ready": "Updating Wisc",
}


def _discord_text(value: str) -> str:
    """Discord activity text is limited to 128 UTF-8 bytes."""
    return value.encode("utf-8")[:128].decode("utf-8", errors="ignore")


def _valid_portrait_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and parsed.netloc == "files.catbox.moe"
            and re.fullmatch(r"/[A-Za-z0-9]+\.png", parsed.path) is not None
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def upload_skin_face(face_png: bytes) -> str | None:
    """Host only a face thumbnail; full skin files and account data stay local."""
    try:
        with Image.open(io.BytesIO(face_png)) as source:
            if source.format != "PNG" or source.size != (8, 8):
                return None
            face = source.convert("RGBA").resize((64, 64), Image.Resampling.NEAREST)
        buffer = io.BytesIO()
        face.save(buffer, format="PNG", optimize=True)
        payload = buffer.getvalue()
    except (OSError, ValueError):
        return None

    for attempt in range(2):
        try:
            response = requests.post(
                "https://catbox.moe/user/api.php",
                data={"reqtype": "fileupload"},
                files={"fileToUpload": ("wisc-face.png", payload, "image/png")},
                timeout=(4.0, 8.0),
            )
            response.raise_for_status()
            url = response.text.strip()
            if _valid_portrait_url(url):
                return url
            return None
        except requests.RequestException:
            if attempt == 0:
                time.sleep(0.35)
                continue
            return None
        except ValueError:
            return None
    return None


class SkinPortraitCache:
    def __init__(self, path: Path | None = None, *, uploader=None):
        self.path = path
        self._uploader = uploader or upload_skin_face
        self._lock = threading.Lock()
        self._urls: dict[str, str] = {}
        self._retry_after: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        if path is not None:
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self._urls = {
                        key: value
                        for key, value in saved.items()
                        if isinstance(key, str)
                        and re.fullmatch(r"[a-f0-9]{64}", key)
                        and isinstance(value, str)
                        and _valid_portrait_url(value)
                    }
            except (OSError, UnicodeError, json.JSONDecodeError):
                pass

    def _save_locked(self) -> None:
        if self.path is None:
            return
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(self._urls, indent=2), encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def invalidate(self, face_png: bytes) -> None:
        """Remove a cached URL if Discord rejects it so it can be re-uploaded."""
        key = hashlib.sha256(face_png).hexdigest()
        with self._lock:
            removed = self._urls.pop(key, None)
            self._failures[key] = 0
            self._retry_after[key] = time.monotonic() + PORTRAIT_RETRY_BACKOFF[0]
            if removed is not None:
                self._save_locked()

    def resolve(self, face_png: bytes) -> str | None:
        key = hashlib.sha256(face_png).hexdigest()
        with self._lock:
            if key in self._urls:
                return self._urls[key]
            now = time.monotonic()
            if now < self._retry_after.get(key, 0):
                return None
            failures = self._failures.get(key, 0)
            delay = (
                PORTRAIT_RETRY_INTERVAL
                if PORTRAIT_RETRY_INTERVAL != 300.0
                else PORTRAIT_RETRY_BACKOFF[min(failures, len(PORTRAIT_RETRY_BACKOFF) - 1)]
            )
            self._retry_after[key] = now + delay
            self._failures[key] = failures + 1
        url = self._uploader(face_png)
        if not isinstance(url, str) or not _valid_portrait_url(url):
            return None
        with self._lock:
            self._urls[key] = url
            self._retry_after.pop(key, None)
            self._failures.pop(key, None)
            self._save_locked()
        return url


def _player_portrait(player_name: str, face_png: bytes | None) -> dict | None:
    if not player_name or not face_png:
        return None
    try:
        with Image.open(io.BytesIO(face_png)) as face:
            if face.format != "PNG" or face.size != (8, 8):
                return None
            face.load()
    except (OSError, ValueError):
        return None
    return {
        "_face_png": face_png,
        "small_text": _discord_text(f"{player_name}'s skin"),
    }


def _format_profile_summary(profile: dict | None) -> tuple[str, str]:
    if not profile:
        return "Unknown version", "Vanilla"
    version = str(profile.get("minecraft_version") or profile.get("version_id") or "Unknown version")
    loader = str(profile.get("loader") or "Vanilla")
    loader_version = str(profile.get("loader_version") or "").strip()
    if loader.casefold() != "vanilla" and loader_version:
        loader = f"{loader} {loader_version}"
    return version, loader


class DiscordPresence:
    def __init__(
        self,
        *,
        enabled: bool = True,
        show_skin: bool = True,
        show_details: bool = True,
        show_buttons: bool = True,
        application_id: str | None = None,
        portrait_cache: SkinPortraitCache | None = None,
        on_status_change=None,
    ):
        configured_id = (
            os.environ.get("WISC_DISCORD_APPLICATION_ID")
            or os.environ.get("GR8_DISCORD_APPLICATION_ID", DISCORD_APPLICATION_ID)
            if application_id is None
            else application_id
        )
        self.application_id = str(configured_id).strip()
        self._enabled = bool(enabled)
        self._show_skin = bool(show_skin)
        self._show_details = bool(show_details)
        self._show_buttons = bool(show_buttons)
        self._page = "home"
        self._launcher_started = int(time.time())
        self._selected_profile: tuple[str, str] | None = None
        self._game: dict | None = None
        self._player: dict | None = None
        self._portrait_cache = portrait_cache or SkinPortraitCache()
        self._on_status_change = on_status_change
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._wake_event: asyncio.Event | None = None
        self._priority_pending = False
        self._force_reconnect = False
        self._status = "disabled" if not self._enabled else "disconnected"
        self._last_error: str | None = None

    def _set_status(self, status: str, error: str | None = None) -> None:
        callback = None
        changed = False
        with self._lock:
            if self._status != status or self._last_error != error:
                self._status = status
                self._last_error = error
                changed = True
                callback = self._on_status_change
        if changed and callback is not None:
            try:
                callback(status, error)
            except Exception:
                pass

    def status(self) -> dict[str, object]:
        with self._lock:
            if AioPresence is None:
                return {"state": "unavailable", "error": "pypresence is not installed"}
            if not self._enabled:
                return {"state": "disabled", "error": None}
            return {"state": self._status, "error": self._last_error}

    def _wakeup(self, *, priority: bool = False) -> None:
        with self._lock:
            if priority:
                self._priority_pending = True
            loop = self._loop
            wake = self._wake_event
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def start(self) -> None:
        if (
            AioPresence is None
            or not self.application_id.isascii()
            or not self.application_id.isdecimal()
            or self._stopped.is_set()
        ):
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._worker,
                name="discord-presence",
                daemon=True,
            )
            self._thread.start()

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        with self._lock:
            if self._enabled == enabled:
                return
            self._enabled = enabled
        self._set_status("disconnected" if enabled else "disabled")
        self._wakeup(priority=True)

    def set_options(
        self,
        *,
        show_skin: bool | None = None,
        show_details: bool | None = None,
        show_buttons: bool | None = None,
    ) -> None:
        changed = False
        with self._lock:
            if show_skin is not None and self._show_skin != bool(show_skin):
                self._show_skin = bool(show_skin)
                changed = True
            if show_details is not None and self._show_details != bool(show_details):
                self._show_details = bool(show_details)
                changed = True
            if show_buttons is not None and self._show_buttons != bool(show_buttons):
                self._show_buttons = bool(show_buttons)
                changed = True
        if changed:
            self._wakeup(priority=True)

    def reconnect(self) -> None:
        with self._lock:
            self._force_reconnect = True
        self._wakeup(priority=True)

    def set_page(self, page_name: str) -> None:
        with self._lock:
            if self._page == page_name:
                return
            self._page = page_name
        self._wakeup()

    def set_selected_profile(self, profile: dict | None) -> None:
        summary = _format_profile_summary(profile) if profile else None
        with self._lock:
            if self._selected_profile == summary:
                return
            self._selected_profile = summary
        self._wakeup()

    def set_player(self, player_name: str, face_png: bytes | None) -> None:
        portrait = _player_portrait(player_name, face_png)
        with self._lock:
            if self._player == portrait:
                return
            self._player = portrait
        self._wakeup()

    def prepare_game(self, profile: dict, *, installing: bool = False, mod_count: int | None = None) -> None:
        self._set_game(profile, "installing" if installing else "launching", mod_count=mod_count)

    def game_started(
        self,
        profile: dict,
        *,
        player_name: str | None = None,
        face_png: bytes | None = None,
        mod_count: int | None = None,
    ) -> None:
        self._set_game(
            profile,
            "playing",
            player_name=player_name,
            face_png=face_png,
            mod_count=mod_count,
        )

    def _set_game(
        self,
        profile: dict,
        phase: str,
        *,
        player_name: str | None = None,
        face_png: bytes | None = None,
        mod_count: int | None = None,
    ) -> None:
        version, loader = _format_profile_summary(profile)
        with self._lock:
            # Keep preparation time stable when the latest release is resolved.
            started = (
                self._game["start"]
                if self._game and (self._game["phase"] == "playing") == (phase == "playing")
                else int(time.time())
            )
            portrait = (
                _player_portrait(player_name, face_png)
                if player_name is not None
                else self._game["player"]
                if self._game
                else self._player
            )
            resolved_mods = (
                mod_count
                if mod_count is not None
                else (self._game.get("mod_count") if self._game else None)
            )
            self._game = {
                "phase": phase,
                "version": version,
                "loader": loader,
                "mod_count": resolved_mods,
                "start": started,
                "player": portrait,
            }
        self._wakeup(priority=True)

    def game_finished(self) -> None:
        with self._lock:
            if self._game is None:
                return
            self._game = None
        self._wakeup(priority=True)

    def _activity(self) -> dict | None:
        with self._lock:
            if not self._enabled:
                return None
            state_text = "In Wisc"
            if self._page == "home" and self._selected_profile and self._show_details:
                sel_ver, sel_loader = self._selected_profile
                state_text = _discord_text(f"Ready: {sel_ver} | {sel_loader}")
            activity: dict = {
                "name": "Wisc",
                "details": PAGE_DETAILS.get(self._page, "Browsing the launcher"),
                "state": state_text,
                "start": self._launcher_started,
                "large_image": DISCORD_LOGO,
                "large_text": "Wisc",
            }
            if self._game:
                details = {
                    "installing": "Installing Minecraft",
                    "launching": "Launching Minecraft",
                    "playing": "Playing Minecraft",
                }[self._game["phase"]]
                if self._show_details:
                    game_state = f"{self._game['version']} | {self._game['loader']}"
                    mod_count = self._game.get("mod_count")
                    if (
                        isinstance(mod_count, int)
                        and mod_count > 0
                        and self._game["loader"].casefold() != "vanilla"
                    ):
                        suffix = "mod" if mod_count == 1 else "mods"
                        game_state = f"{game_state} ({mod_count} {suffix})"
                else:
                    game_state = "In-Game"
                activity.update(
                    details=details,
                    state=_discord_text(game_state),
                    start=self._game["start"],
                )
            portrait = (self._game["player"] if self._game else self._player) if self._show_skin else None
            if portrait:
                activity.update(portrait)
            if self._show_buttons:
                activity["buttons"] = [{"label": "Get Wisc Launcher", "url": WISC_PROJECT_URL}]
            return activity

    def stop(self) -> None:
        """Cancel pending IPC and clear presence before closing the connection."""
        with self._lock:
            was_stopped = self._stopped.is_set()
            self._stopped.set()
            loop, task, thread = self._loop, self._task, self._thread
        if not was_stopped and loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _worker(self) -> None:
        try:
            asyncio.run(self._run())
        finally:
            with self._lock:
                self._loop = self._task = self._wake_event = None

    @staticmethod
    async def _disconnect(client, *, clear: bool = False) -> None:
        if client is None:
            return
        try:
            if clear:
                try:
                    await asyncio.wait_for(client.clear(), timeout=1.0)
                except Exception:
                    pass
        finally:
            # AioPresence.close() closes its event loop. The worker owns that
            # loop, so close just the IPC transport, including on cancellation.
            writer = getattr(client, "sock_writer", None)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
        await asyncio.sleep(0)

    async def _send_with_fallback(self, client, payload: dict, face_png: bytes | None) -> bool:
        """Send activity to Discord, falling back if optional portrait or buttons are rejected."""
        try:
            await asyncio.wait_for(client.update(**payload), timeout=IPC_TIMEOUT)
            return True
        except ServerError:
            # Drop optional portrait first (and invalidate stale cached URL if any).
            if payload.get("small_image"):
                if face_png:
                    self._portrait_cache.invalidate(face_png)
                no_portrait = {
                    key: value
                    for key, value in payload.items()
                    if key not in ("small_image", "small_text")
                }
                try:
                    await asyncio.wait_for(client.update(**no_portrait), timeout=IPC_TIMEOUT)
                    return True
                except ServerError:
                    payload = no_portrait
            if payload.get("buttons"):
                no_buttons = {key: value for key, value in payload.items() if key != "buttons"}
                await asyncio.wait_for(client.update(**no_buttons), timeout=IPC_TIMEOUT)
                return True
            raise

    async def _update_activity(self, client, activity: dict) -> tuple[bool, bool]:
        """Returns (sent_ok, portrait_resolved_or_unused)."""
        payload = dict(activity)
        face_png = payload.pop("_face_png", None)
        portrait_ok = True
        if face_png:
            url = await asyncio.to_thread(self._portrait_cache.resolve, face_png)
            if self._stopped.is_set() or self._activity() != activity:
                return False, False
            if url:
                payload["small_image"] = url
            else:
                payload.pop("small_text", None)
                portrait_ok = False
        await self._send_with_fallback(client, payload, face_png)
        return True, portrait_ok

    async def _wait_until(self, wake: asyncio.Event, timeout: float) -> None:
        if wake.is_set():
            wake.clear()
            return
        try:
            await asyncio.wait_for(wake.wait(), timeout=max(0.05, timeout))
        except asyncio.TimeoutError:
            pass
        finally:
            wake.clear()

    async def _run(self) -> None:
        wake = asyncio.Event()
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
            self._wake_event = wake
        client = None
        last_activity = None
        last_portrait_ok = True
        next_connect = next_update = last_update = 0.0
        reconnect_attempt = 0
        try:
            while not self._stopped.is_set():
                with self._lock:
                    force_reconnect = self._force_reconnect
                    self._force_reconnect = False
                if force_reconnect and client is not None:
                    await self._disconnect(client, clear=False)
                    client = None
                    last_activity = None
                    next_connect = 0.0
                    reconnect_attempt = 0

                activity = self._activity()
                now = time.monotonic()
                if activity is None:
                    await self._disconnect(client, clear=True)
                    client = None
                    last_activity = None
                    last_portrait_ok = True
                    next_connect = next_update = 0.0
                    reconnect_attempt = 0
                    self._set_status("disabled")
                    await self._wait_until(wake, HEARTBEAT_INTERVAL)
                    continue

                try:
                    if client is not None:
                        writer = getattr(client, "sock_writer", None)
                        is_closing = getattr(writer, "is_closing", None)
                        if callable(is_closing) and is_closing():
                            raise ConnectionResetError("Discord IPC pipe closed")

                    if client is None and now >= next_connect:
                        self._set_status("connecting")
                        client = AioPresence(
                            self.application_id,
                            loop=self._loop,
                            connection_timeout=IPC_TIMEOUT,
                            response_timeout=IPC_TIMEOUT,
                        )
                        await asyncio.wait_for(client.connect(), timeout=IPC_TIMEOUT)
                        reconnect_attempt = 0
                        last_activity = None
                        last_portrait_ok = True
                        next_update = 0.0
                        self._set_status("connected")

                    with self._lock:
                        priority = self._priority_pending
                        if priority:
                            self._priority_pending = False

                    effective_next = (
                        last_update + PRIORITY_UPDATE_INTERVAL if priority else next_update
                    )
                    needs_update = (
                        activity != last_activity
                        or not last_portrait_ok
                        or now - last_update >= HEARTBEAT_INTERVAL
                    )
                    if client is not None and needs_update and now >= effective_next:
                        # Read again after connecting to pick up navigation,
                        # launch changes, or a toggle during the handshake.
                        activity = self._activity()
                        if activity is not None and not self._stopped.is_set():
                            sent_at = time.monotonic()
                            sent, portrait_ok = await self._update_activity(client, activity)
                            if sent:
                                last_activity = activity
                                last_portrait_ok = portrait_ok
                                last_update = sent_at
                                next_update = last_update + UPDATE_INTERVAL
                                self._set_status("connected")
                                continue
                except Exception as exc:
                    # Discord may be absent, closed, or restarting. Retry
                    # quietly without interfering with Minecraft or the UI.
                    await self._disconnect(client)
                    client = None
                    last_activity = None
                    last_portrait_ok = True
                    delay = (
                        RECONNECT_INTERVAL
                        if RECONNECT_INTERVAL != 15.0
                        else RECONNECT_BACKOFF[min(reconnect_attempt, len(RECONNECT_BACKOFF) - 1)]
                    )
                    reconnect_attempt += 1
                    next_connect = time.monotonic() + delay
                    self._set_status("disconnected", str(exc) or type(exc).__name__)

                now = time.monotonic()
                if client is None:
                    wait_for = max(POLL_INTERVAL, next_connect - now)
                else:
                    heartbeat_due = max(POLL_INTERVAL, (last_update + HEARTBEAT_INTERVAL) - now)
                    if activity != last_activity or not last_portrait_ok:
                        wait_for = min(heartbeat_due, max(POLL_INTERVAL, next_update - now))
                    else:
                        wait_for = heartbeat_due
                await self._wait_until(wake, wait_for)
        except asyncio.CancelledError:
            pass
        finally:
            await self._disconnect(client, clear=True)
