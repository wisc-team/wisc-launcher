"""Wisc Client companion-mod staging, bracket matching, and config sync.

Fail-safe by design: an unsupported Minecraft version, missing Fabric API, or
absent companion JAR never blocks a game launch. Stale or duplicate
``wisc-client-*.jar`` files are always swept from ``mods/`` before launch so
Fabric never hits a duplicate-mod-id or wrong-version classload crash.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import zipfile

import requests

from wisc.core.paths import ASSETS_DIR, RESOURCE_ROOT, launcher_data_dir

CLIENT_JAR_PREFIX = "wisc-client-"
CLIENT_CONFIG_FILENAME = "wisc-client.json"
BUNDLED_CLIENT_JARS_DIR = ASSETS_DIR / "client-jars"
SIBLING_CLIENT_REPO_DIR = RESOURCE_ROOT.parent / "wisc-client"
DEFAULT_BRACKETS_PATH = BUNDLED_CLIENT_JARS_DIR / "brackets.json"
REMOTE_RELEASE_BASE = "https://github.com/wisc-team/wisc-client/releases/latest/download"
_REMOTE_TTL_SECONDS = 6 * 3600
_REMOTE_TIMEOUT = (5, 15)
_MAX_REMOTE_JAR_BYTES = 32 * 1024 * 1024

_SUPPORTED_LOADERS = frozenset({"fabric", "quilt"})
_MC_VERSION_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)*(?![A-Za-z0-9]*[A-Za-z])")

DEFAULT_CLIENT_MODULES: dict[str, bool] = {
    "hud": True,
    "fps_display": True,
    "coordinates": True,
    "zoom": True,
    "fullbright": False,
    "freelook": False,
}


def parse_mc_version(text: str | None) -> tuple[int, int, int] | None:
    """Parse a comparable ``(major, minor, patch)`` tuple from a version string.

    Snapshots (for example ``25w06a``) return ``None`` because they do not map
    to a stable release bracket.
    """
    if not text:
        return None
    cleaned = re.split(r"-(?:forge|fabric|quilt|neoforge)(?:-|$)", str(text), maxsplit=1, flags=re.I)[0]
    cleaned = re.sub(r"-(?:pre|rc)-?\d+$", "", cleaned, flags=re.I)
    matches = _MC_VERSION_RE.findall(cleaned)
    if not matches:
        return None
    parts = [int(part) for part in matches[-1].split(".")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


def load_brackets(brackets_path: Path | None = None) -> dict:
    """Load the shared ``brackets.json`` matrix, or an empty dict if missing."""
    candidates = (
        (Path(brackets_path),)
        if brackets_path is not None
        else (DEFAULT_BRACKETS_PATH, SIBLING_CLIENT_REPO_DIR / "brackets.json")
    )
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("brackets"), list):
            return data
    return {}


def _bracket_matches_version(bracket: dict, target: tuple[int, int, int]) -> int:
    """Return match specificity (>0) if *bracket* supports *target*, else 0.

    Higher scores win:
      3 = exact key/compile_against match
      2 = explicit min/max range match
      1 = same (major, minor) series fallback when ``depends`` uses ``~``
    """
    if not isinstance(bracket, dict):
        return 0
    key_ver = parse_mc_version(bracket.get("key") or bracket.get("compile_against"))
    if key_ver is None:
        return 0
    if key_ver == target:
        return 3

    min_ver = parse_mc_version(bracket.get("min_version"))
    max_ver = parse_mc_version(bracket.get("max_version"))
    if min_ver is not None and max_ver is not None:
        if min_ver <= target <= max_ver:
            return 2
        return 0

    depends = str(bracket.get("depends") or "").strip()
    if depends.startswith("~") and key_ver[:2] == target[:2] and target >= key_ver:
        return 1
    return 0


def match_bracket(
    mc_version: str | None,
    loader: str | None,
    brackets_data: dict | None = None,
) -> dict | None:
    """Find the best matching bracket for *mc_version* and *loader*."""
    normalized_loader = str(loader or "").strip().lower()
    if normalized_loader not in _SUPPORTED_LOADERS:
        return None
    target = parse_mc_version(mc_version)
    if target is None:
        return None
    data = brackets_data if brackets_data is not None else load_brackets()
    brackets = data.get("brackets")
    if not isinstance(brackets, list):
        return None

    best_score = 0
    best_bracket: dict | None = None
    best_ver: tuple[int, int, int] = (0, 0, 0)
    for entry in brackets:
        score = _bracket_matches_version(entry, target)
        if score <= 0:
            continue
        entry_ver = parse_mc_version(entry.get("key") or entry.get("compile_against")) or (0, 0, 0)
        if score > best_score or (score == best_score and entry_ver > best_ver):
            best_score = score
            best_bracket = entry
            best_ver = entry_ver
    return best_bracket


def verify_client_jar(jar_path: Path) -> bool:
    """Return True if *jar_path* is a readable Fabric mod JAR."""
    if not jar_path.is_file():
        return False
    try:
        with zipfile.ZipFile(jar_path, "r") as archive:
            return "fabric.mod.json" in archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def find_client_jar(
    mc_version: str | None,
    loader: str | None,
    *,
    brackets_data: dict | None = None,
    jar_dirs: tuple[Path, ...] | None = None,
) -> Path | None:
    """Locate a verified companion JAR for *mc_version* and *loader*."""
    data = brackets_data if brackets_data is not None else load_brackets()
    bracket = match_bracket(mc_version, loader, data)
    if bracket is None:
        return None

    mod_version = str(data.get("mod_version") or "0.1.0")
    key = str(bracket.get("key") or bracket.get("compile_against") or "")
    template = str(data.get("jar_name") or "wisc-client-{version}+mc{key}.jar")
    expected_name = template.format(version=mod_version, key=key)

    search_dirs = (
        jar_dirs
        if jar_dirs is not None
        else (BUNDLED_CLIENT_JARS_DIR, SIBLING_CLIENT_REPO_DIR / "dist")
    )
    for directory in search_dirs:
        candidate = Path(directory) / expected_name
        if verify_client_jar(candidate):
            return candidate
    return None


def cleanup_stale_client_jars(mods_dir: Path, keep_name: str | None = None) -> list[Path]:
    """Remove outdated or duplicate ``wisc-client-*.jar`` files from *mods_dir*."""
    removed: list[Path] = []
    if not mods_dir.is_dir():
        return removed
    keep_folded = keep_name.casefold() if keep_name else None
    for entry in mods_dir.iterdir():
        if not entry.is_file() or entry.is_symlink():
            continue
        folded = entry.name.casefold()
        if not folded.startswith(CLIENT_JAR_PREFIX):
            continue
        if not folded.endswith((".jar", ".jar.disabled")):
            continue
        if keep_folded and folded == keep_folded:
            continue
        try:
            entry.unlink()
            removed.append(entry)
        except OSError:
            pass
    return removed


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def client_cache_dir(minecraft_dir: str | Path | None = None) -> Path | None:
    if minecraft_dir is None:
        return None
    return launcher_data_dir(minecraft_dir) / "client-cache"


def _is_fresh(path: Path, ttl_seconds: int = _REMOTE_TTL_SECONDS) -> bool:
    try:
        return path.is_file() and (time.time() - path.stat().st_mtime) < ttl_seconds
    except OSError:
        return False


def sync_remote_client_assets(
    mc_version: str | None,
    loader: str | None,
    *,
    minecraft_dir: str | Path | None = None,
    cache_dir: Path | None = None,
    online_available: bool = True,
    release_base: str = REMOTE_RELEASE_BASE,
    http_get=None,
) -> tuple[dict | None, Path | None]:
    """Fetch/cache ``brackets.json`` and matching companion JAR from GitHub Releases.

    Fail-safe: network errors or missing remote assets return cached/None cleanly.
    """
    normalized_loader = str(loader or "").strip().lower()
    if normalized_loader not in _SUPPORTED_LOADERS or parse_mc_version(mc_version) is None:
        return None, None

    target_cache = cache_dir if cache_dir is not None else client_cache_dir(minecraft_dir)
    if target_cache is None:
        return None, None
    target_cache.mkdir(parents=True, exist_ok=True)
    cached_brackets_path = target_cache / "brackets.json"
    getter = http_get if http_get is not None else requests.get

    brackets_data = load_brackets(cached_brackets_path) if cached_brackets_path.is_file() else {}
    if online_available and (not brackets_data or not _is_fresh(cached_brackets_path)):
        try:
            resp = getter(f"{release_base.rstrip('/')}/brackets.json", timeout=_REMOTE_TIMEOUT)
            resp.raise_for_status()
            fetched = resp.json()
            if isinstance(fetched, dict) and isinstance(fetched.get("brackets"), list):
                _atomic_write_json(cached_brackets_path, fetched)
                brackets_data = fetched
        except Exception:
            pass

    if not brackets_data:
        return None, target_cache

    bracket = match_bracket(mc_version, loader, brackets_data)
    if bracket is None:
        return brackets_data, target_cache

    mod_version = str(brackets_data.get("mod_version") or "0.1.0")
    key = str(bracket.get("key") or bracket.get("compile_against") or "")
    template = str(brackets_data.get("jar_name") or "wisc-client-{version}+mc{key}.jar")
    jar_name = template.format(version=mod_version, key=key)
    expected_sha = str(bracket.get("sha256") or "").strip().lower()
    cached_jar = target_cache / jar_name

    needs_download = not verify_client_jar(cached_jar)
    if not needs_download and expected_sha:
        needs_download = _sha256(cached_jar).lower() != expected_sha

    if online_available and needs_download:
        tmp_path: Path | None = None
        try:
            resp = getter(f"{release_base.rstrip('/')}/{jar_name}", timeout=_REMOTE_TIMEOUT, stream=True)
            resp.raise_for_status()
            with tempfile.NamedTemporaryFile(dir=target_cache, prefix=".wisc-dl-", suffix=".tmp", delete=False) as tmp:
                tmp_path = Path(tmp.name)
                total = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > _MAX_REMOTE_JAR_BYTES:
                        raise ValueError("Remote client JAR exceeds size limit.")
                    tmp.write(chunk)
            if verify_client_jar(tmp_path) and (not expected_sha or _sha256(tmp_path).lower() == expected_sha):
                tmp_path.replace(cached_jar)
        except Exception:
            pass
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    return brackets_data, target_cache


def stage_client_jar(
    game_dir: Path,
    mc_version: str | None,
    loader: str | None,
    *,
    enabled: bool = True,
    brackets_data: dict | None = None,
    jar_dirs: tuple[Path, ...] | None = None,
) -> Path | None:
    """Stage the matching Wisc Client JAR into ``<game_dir>/mods`` or clean up if disabled."""
    mods_dir = Path(game_dir) / "mods"
    if not enabled:
        cleanup_stale_client_jars(mods_dir)
        return None

    source_jar = find_client_jar(
        mc_version,
        loader,
        brackets_data=brackets_data,
        jar_dirs=jar_dirs,
    )
    if source_jar is None:
        cleanup_stale_client_jars(mods_dir)
        return None

    mods_dir.mkdir(parents=True, exist_ok=True)
    cleanup_stale_client_jars(mods_dir, keep_name=source_jar.name)
    target_jar = mods_dir / source_jar.name
    try:
        if (
            target_jar.is_file()
            and target_jar.stat().st_size == source_jar.stat().st_size
            and _sha256(target_jar) == _sha256(source_jar)
        ):
            return target_jar
        with tempfile.NamedTemporaryFile(dir=mods_dir, prefix=".wisc-client-", suffix=".tmp", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            shutil.copy2(source_jar, tmp_path)
            tmp_path.replace(target_jar)
        finally:
            tmp_path.unlink(missing_ok=True)
        return target_jar
    except OSError:
        return None


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".wisc-cfg-", suffix=".tmp", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def sync_client_config(
    game_dir: Path,
    *,
    enabled: bool,
    username: str,
    account_type: str,
    account_uuid: str,
    settings: dict | None = None,
    profile: dict | None = None,
    bridge_port: int | None = None,
    bridge_token_file: Path | None = None,
) -> Path:
    """Write ``<game_dir>/config/wisc-client.json`` for the companion mod."""
    merged_modules = DEFAULT_CLIENT_MODULES.copy()
    if isinstance(settings, dict) and isinstance(settings.get("wisc_client_modules"), dict):
        for key, value in settings["wisc_client_modules"].items():
            if key in merged_modules:
                merged_modules[key] = bool(value)
    if isinstance(profile, dict) and isinstance(profile.get("wisc_client_modules"), dict):
        for key, value in profile["wisc_client_modules"].items():
            if key in merged_modules:
                merged_modules[key] = bool(value)

    payload = {
        "schema": 1,
        "enabled": bool(enabled),
        "account": {
            "username": str(username or "Player"),
            "type": str(account_type or "offline"),
            "uuid": str(account_uuid or ""),
        },
        "modules": merged_modules,
        "bridge": {
            "port": int(bridge_port) if bridge_port else 0,
            "tokenFile": str(bridge_token_file) if bridge_token_file else "",
        },
    }
    config_path = Path(game_dir) / "config" / CLIENT_CONFIG_FILENAME
    _atomic_write_json(config_path, payload)
    return config_path


def is_client_enabled(settings: dict | None = None, profile: dict | None = None) -> bool:
    """Resolve whether Wisc Client is enabled for *profile* or global *settings*."""
    if isinstance(profile, dict) and "wisc_client_enabled" in profile:
        return bool(profile.get("wisc_client_enabled"))
    if isinstance(settings, dict) and "wisc_client_enabled" in settings:
        return bool(settings.get("wisc_client_enabled"))
    return True
