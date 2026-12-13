"""Account-scoped cloud skin wardrobe and its offline preview cache."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path

from wisc.core import storage
from wisc.services import wisc_auth as auth

SKIN_LIMIT = 10
CAPE_LIMIT = 10
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _directory(account: dict) -> Path:
    return storage.get_wisc_cache_dir(account["user_id"]) / "wardrobe"


def _image_path(account: dict, row: dict) -> Path:
    if not _ID.fullmatch(str(row.get("id", ""))):
        raise ValueError("Invalid saved skin ID.")
    return _directory(account) / f"{row['id']}-{auth._wisc_texture_hash(row)}.png"


def cached_wardrobe(account: dict) -> dict:
    try:
        data = json.loads((_directory(account) / "wardrobe.json").read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("user_id") != account["user_id"]:
            return {}
        rows = data["textures"]
        if not isinstance(rows, list) or len(rows) > SKIN_LIMIT + CAPE_LIMIT:
            return {}
        if any(sum(row.get("kind") == kind for row in rows) > 10 for kind in ("skin", "cape")):
            return {}
        for row in rows:
            _image_path(account, row)
            if row.get("kind") not in ("skin", "cape") or (row["kind"] == "skin" and row.get("model") not in ("classic", "slim")):
                return {}
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _atomic_write(path: Path, data: bytes) -> None:
    # All wardrobe writes are serialized by the Wisc session lock.
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def cape_thumbnail(image) -> bytes:
    """Show the cape cloth itself, preserving its pixel artwork and transparency."""
    from io import BytesIO
    from PIL import Image
    from wisc.services.skins import _cape_atlas

    cloth = _cape_atlas(image).crop((1, 1, 11, 17)).resize((80, 128), Image.Resampling.NEAREST)
    preview = Image.new("RGBA", (120, 160))
    preview.paste(cloth, (20, 16), cloth)
    buffer = BytesIO()
    preview.save(buffer, format="PNG")
    return buffer.getvalue()


def cached_entries(account: dict, *, kind: str = "skin") -> tuple[list[dict], str | None]:
    """Prepare small static model images on a worker, never on the GUI thread."""
    from wisc.services import skins

    data = cached_wardrobe(account)
    entries = []
    for row in data.get("textures", []):
        if row.get("kind") != kind:
            continue
        entry = dict(row)
        try:
            path = _image_path(account, row)
            thumbnail = path.with_suffix(".thumb-v2.png")
            if thumbnail.is_file() and path.is_file():
                entry["thumbnail"] = thumbnail.read_bytes()
            else:
                _, image = skins.read_wisc_texture(kind, path)
                if kind == "cape":
                    entry["thumbnail"] = cape_thumbnail(image)
                else:
                    renderer = skins.SkinRenderer(skins.ensure_64x64(image), row.get("model", "classic"), "standing")
                    entry["thumbnail"] = renderer.render_bytes(width=120, height=160, scale=3.8)
                _atomic_write(thumbnail, entry["thumbnail"])
        except (OSError, ValueError):
            entry["thumbnail"] = b""
        entries.append(entry)
    return entries, data.get(f"active_{kind}_id")


def _fresh(account: dict) -> bool:
    from wisc.services.skins import MAX_WISC_TEXTURE_BYTES

    data = cached_wardrobe(account)
    try:
        if not 0 <= time.time() - data["checked_at"] < 3600:
            return False
        if data.get("wardrobe_version", 0) < 2:
            return False
        if data.get("active_snapshot") != auth._wisc_texture_cache_snapshot(account):
            return False
        for row in data["textures"]:
            with _image_path(account, row).open("rb") as file:
                if hashlib.sha256(file.read(MAX_WISC_TEXTURE_BYTES + 1)).hexdigest() != row["sha256"]:
                    return False
        return auth._wisc_texture_cache_is_fresh(account)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _store_listing(account: dict, payload: dict) -> None:
    from wisc.services.skins import MAX_WISC_TEXTURE_BYTES

    auth._texture_profile(account, payload)
    rows = payload.get("textures")
    if not isinstance(rows, list):
        raise auth.WiscAuthError("Invalid wardrobe response.", code="INVALID_TEXTURE")
    rows = [row for row in rows if isinstance(row, dict) and row.get("kind") in ("skin", "cape")]
    if any(sum(row["kind"] == kind for row in rows) > 10 for kind in ("skin", "cape")):
        raise auth.WiscAuthError("Invalid wardrobe size.", code="INVALID_TEXTURE")
    # Prime saved images before syncing the active cache, avoiding a second download.
    for row in rows:
        path = _image_path(account, row)
        digest = auth._wisc_texture_hash(row)
        try:
            with path.open("rb") as file:
                valid = hashlib.sha256(file.read(MAX_WISC_TEXTURE_BYTES + 1)).hexdigest() == digest
        except OSError:
            valid = False
        if not valid:
            active = storage.get_wisc_cache_dir(account["user_id"]) / f"{row['kind']}.png"
            try:
                image = active.read_bytes() if active.stat().st_size <= MAX_WISC_TEXTURE_BYTES else b""
            except OSError:
                image = b""
            if hashlib.sha256(image).hexdigest() != digest:
                image = auth._download_wisc_texture(row, row["kind"], digest, None)
            _atomic_write(path, image)
    active_id = payload["profile"].get("active_skin_id")
    active_cape_id = payload.get("active_cape_id")
    for kind, key in (("skin", active_id), ("cape", active_cape_id)):
        active_row = next((row for row in rows if row["id"] == key and row["kind"] == kind), None)
        if active_row:
            auth._write_wisc_texture(account["user_id"], kind, _image_path(account, active_row).read_bytes())
    updated = auth._refresh_wisc_texture_cache(account, base_url=None, session=None, payload=payload)
    metadata = {"user_id": account["user_id"], "textures": rows, "active_skin_id": active_id,
                "active_cape_id": active_cape_id, "wardrobe_version": payload.get("wardrobe_version", 1),
                "active_snapshot": auth._wisc_texture_cache_snapshot(updated),
                "checked_at": time.time()}
    _atomic_write(_directory(updated) / "wardrobe.json", json.dumps(metadata).encode("utf-8"))
    keep = {"wardrobe.json"}
    for row in rows:
        path = _image_path(account, row)
        keep.update((path.name, path.with_suffix(".thumb.png").name))
    for path in _directory(account).glob("*.png"):
        if path.name not in keep:
            path.unlink(missing_ok=True)


def refresh_wardrobe(account_id: str, *, force: bool = False) -> None:
    account = storage.get_wisc_account(account_id)
    if account is None:
        raise auth.WiscAuthError("Wisc account not found.", code="NOT_FOUND")
    if not force and _fresh(account):
        return
    with auth._SESSION_LOCK:
        account = auth._sync_wisc_session(auth._saved_wisc_account(account_id), base_url=None, session=None)
        payload = auth._request_json("GET", "/textures", access_token=auth._require_wisc_access(account))
        _store_listing(account, payload)


def _mutate(account_id: str, method: str, route: str, body: dict | None = None,
            *, image: bytes | None = None) -> None:
    with auth._SESSION_LOCK:
        account = auth._sync_wisc_session(auth._saved_wisc_account(account_id), base_url=None, session=None)
        try:
            result = auth._request_json(method, route, json_body=body, access_token=auth._require_wisc_access(account))
        except auth.WiscAuthError as error:
            if route in ("/wardrobe/skins", "/wardrobe/capes") and error.status_code in (404, 405):
                raise auth.WiscAuthError(
                    "The server needs the cloud wardrobe update before saving skins or capes. Your saved items were not changed.",
                    code="WARDROBE_UPDATE_REQUIRED") from error
            raise
        # A committed mutation invalidates freshness even if the follow-up download fails.
        try:
            metadata = cached_wardrobe(account)
            if metadata:
                metadata["checked_at"] = 0
                _atomic_write(_directory(account) / "wardrobe.json", json.dumps(metadata).encode("utf-8"))
            (storage.get_wisc_cache_dir(account["user_id"]) / "textures.json").unlink(missing_ok=True)
            if "profile" in result:
                account = auth._apply_wisc_profile(account, result)
            row = result.get("texture")
            if image is not None and isinstance(row, dict) and hashlib.sha256(image).hexdigest() == row.get("sha256"):
                _atomic_write(_image_path(account, row), image)
            listing = auth._request_json("GET", "/textures", access_token=auth._require_wisc_access(account))
            _store_listing(account, listing)
        except (OSError, ValueError, auth.WiscAuthError) as error:
            raise auth.WiscAuthError("Saved in your account. Refresh to update this PC.",
                                     code="WARDROBE_CACHE_FAILED") from error


def activate_skin(account_id: str, texture_id: str) -> None:
    if not _ID.fullmatch(texture_id):
        raise ValueError("Invalid saved skin ID.")
    _mutate(account_id, "POST", f"/textures/{texture_id}/activate")


def save_skin(account_id: str, path: Path, name: str, model: str, *, activate: bool = False,
              replace_id: str | None = None) -> None:
    save_texture(account_id, path, name, model, activate=activate, replace_id=replace_id)


def save_texture(account_id: str, path: Path, name: str, model: str = "classic", *, kind: str = "skin",
                 activate: bool = False, replace_id: str | None = None) -> None:
    from wisc.services.skins import read_wisc_texture

    if kind not in ("skin", "cape") or not name.strip() or len(name.strip()) > 32 or model not in ("classic", "slim"):
        raise ValueError("Choose a name and skin model.")
    if replace_id is not None and not _ID.fullmatch(replace_id):
        raise ValueError("Invalid saved skin ID.")
    data, _ = read_wisc_texture(kind, path)
    _mutate(account_id, "POST", f"/wardrobe/{kind}s", {"kind": kind, "name": name.strip(), "model": model if kind == "skin" else None,
        "activate": activate, "replace_id": replace_id, "image": base64.b64encode(data).decode("ascii")}, image=data)


def rename_skin(account_id: str, texture_id: str, name: str) -> None:
    if not _ID.fullmatch(texture_id) or not name.strip() or len(name.strip()) > 32:
        raise ValueError("Use a skin name of 1–32 characters.")
    _mutate(account_id, "PATCH", f"/textures/{texture_id}", {"name": name.strip()})


def delete_skin(account_id: str, texture_id: str) -> None:
    if not _ID.fullmatch(texture_id):
        raise ValueError("Invalid saved skin ID.")
    _mutate(account_id, "DELETE", f"/textures/{texture_id}")
