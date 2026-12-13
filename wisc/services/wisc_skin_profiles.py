"""Read-only Wisc profile lookups for the Minecraft texture bridge."""

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from wisc.services.wisc_auth import WiscAuthError, get_wisc_web_url


_PROFILE_PATH = "/sessionserver/session/minecraft/profile/"
_MAX_JSON_BYTES = 32 * 1024


def _public_json(url: str) -> dict | None:
    try:
        with requests.get(url, timeout=(0.7, 1.2), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return None
            data = bytearray()
            for chunk in response.iter_content(4096):
                data.extend(chunk)
                if len(data) > _MAX_JSON_BYTES:
                    return None
        payload = json.loads(data)
        return payload if isinstance(payload, dict) else None
    except (requests.RequestException, OSError, ValueError):
        return None


@dataclass(frozen=True)
class WiscSkinProfiles:
    base_url: str
    public_key: str

    def get_texture_property(self, player_id: str, username: str) -> bytes | None:
        if not re.fullmatch(r"[0-9a-f]{32}", player_id) or not re.fullmatch(r"[A-Za-z0-9_]{3,16}", username):
            return None
        # Only the exact Java offline UUID may resolve by name. Never substitute
        # another account's textures for an arbitrary online UUID.
        offline_id = bytearray(hashlib.md5(("OfflinePlayer:" + username).encode()).digest())
        offline_id[6] = (offline_id[6] & 0x0f) | 0x30
        offline_id[8] = (offline_id[8] & 0x3f) | 0x80
        by_name = player_id == offline_id.hex()
        path = "/user/profile/name/" + username if by_name else _PROFILE_PATH + player_id
        profile = _public_json(self.base_url + path + "?unsigned=false")
        if not profile or str(profile.get("name", "")).casefold() != username.casefold():
            return None
        resolved_id = profile.get("id")
        if not isinstance(resolved_id, str) or not re.fullmatch(r"[0-9a-f]{32}", resolved_id):
            return None
        if not by_name and resolved_id != player_id:
            return None
        properties = profile.get("properties")
        if not isinstance(properties, list):
            return None
        for property in properties:
            if not isinstance(property, dict) or property.get("name") != "textures":
                continue
            value, signature = property.get("value"), property.get("signature")
            if not isinstance(value, str) or not isinstance(signature, str):
                return None
            try:
                payload = json.loads(base64.b64decode(value, validate=True))
                base64.b64decode(signature, validate=True)
            except ValueError:
                return None
            if not isinstance(payload, dict) or payload.get("profileId") != resolved_id:
                return None
            if str(payload.get("profileName", "")).casefold() != username.casefold():
                return None
            # The Java agent verifies this property with the Wisc RSA public key.
            return (value + "\n" + signature + "\n").encode("ascii")
        return None


def get_wisc_skin_profiles() -> WiscSkinProfiles | None:
    try:
        origin = get_wisc_web_url()
        parsed = urlsplit(origin)
        if parsed.username is not None or parsed.password is not None:
            return None
    except (WiscAuthError, ValueError):
        return None
    base_url = origin + "/api/yggdrasil"
    metadata = _public_json(base_url)
    pem = metadata.get("signaturePublickey") if metadata else None
    if not isinstance(pem, str):
        return None
    begin, end = "-----BEGIN PUBLIC KEY-----", "-----END PUBLIC KEY-----"
    pem = pem.strip()
    if not pem.startswith(begin) or not pem.endswith(end):
        return None
    public_key = "".join(pem[len(begin):-len(end)].split())
    try:
        if not 128 <= len(base64.b64decode(public_key, validate=True)) <= 1024:
            return None
    except ValueError:
        return None
    return WiscSkinProfiles(base_url, public_key)
