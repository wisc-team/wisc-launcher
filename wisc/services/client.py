"""Wisc Client companion-mod staging, bracket matching, and config sync.

Only explicitly marked Wisc profiles enable the companion. Asset helpers
return None when unavailable so the launch service can report the missing
required client. Stale or duplicate ``wisc-client-*.jar`` files are swept from
``mods/`` before launch to avoid duplicate-mod-id or wrong-version crashes.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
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
        if _verified(candidate, bracket):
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


_SYNC_LOCK = threading.Lock()
_JAR_TEMPLATE = "wisc-client-{version}+mc{key}.jar"


def _release_version(data: dict) -> tuple[int, ...]:
    value = data.get("mod_version")
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", value):
        return tuple(map(int, value.split(".")))
    return ()


def _valid_release(data: object) -> bool:
    if not isinstance(data, dict) or not _release_version(data) or data.get("jar_name") != _JAR_TEMPLATE:
        return False
    entries = data.get("brackets")
    return isinstance(entries, list) and 0 < len(entries) <= 100 and all(
        isinstance(entry, dict)
        and re.fullmatch(r"[0-9][0-9.-]{0,63}", str(entry.get("key")))
        and re.fullmatch(r"[a-f0-9]{64}", str(entry.get("sha256")))
        and all(isinstance(entry.get(field, ""), str) and len(entry.get(field, "")) <= 64
                for field in ("key", "min_version", "max_version", "compile_against", "depends"))
        for entry in entries
    )


def _verified(path: Path, bracket: dict) -> bool:
    try:
        return verify_client_jar(path) and (not bracket.get("sha256") or _sha256(path) == bracket["sha256"])
    except OSError:
        return False


def _fetch_release(getter, base: str) -> dict:
    try:
        response = getter(f"{base}/brackets.json", timeout=_REMOTE_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        if _valid_release(data):
            return data
    except (requests.RequestException, OSError, ValueError, RecursionError):
        pass
    return {}


def _download_jar(getter, base: str, path: Path, bracket: dict) -> None:
    tmp_path = None
    response = getter(f"{base}/{path.name}", timeout=_REMOTE_TIMEOUT, stream=True)
    try:
        response.raise_for_status()
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".wisc-dl-", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            for chunk in response.iter_content(chunk_size=65536):
                if tmp.tell() + len(chunk) > _MAX_REMOTE_JAR_BYTES:
                    raise ValueError("Remote client JAR exceeds size limit.")
                tmp.write(chunk)
        if _verified(tmp_path, bracket):
            tmp_path.replace(path)
    finally:
        if hasattr(response, "close"):
            response.close()
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _sync_target(mc_version: str, loader: str, cache: Path, release: dict, getter, base: str) -> dict | None:
    # Keep the last working manifest per Minecraft version even if another bracket updates first.
    target = parse_mc_version(mc_version)
    if target is None:
        return None
    snapshot = cache / ("verified-" + ".".join(map(str, target)) + ".json")
    manifest = cache / "brackets.json"
    bundled = load_brackets()
    candidates = [release, load_brackets(snapshot), load_brackets(manifest)]
    for data in sorted(filter(_valid_release, candidates), key=_release_version, reverse=True):
        if _release_version(data) < _release_version(bundled):
            break
        bracket = match_bracket(mc_version, loader, data)
        if not bracket:
            continue
        name = _JAR_TEMPLATE.format(version=data["mod_version"], key=bracket["key"])
        path = cache / name
        if (data is release and getter and not _verified(path, bracket)
                and not _verified(BUNDLED_CLIENT_JARS_DIR / name, bracket)):
            try:
                pinned = (base.replace("/latest/download", "/download/v" + data["mod_version"])
                          if base == REMOTE_RELEASE_BASE else base)
                _download_jar(getter, pinned, path, bracket)
            except (requests.RequestException, OSError, ValueError):
                continue
        if not (_verified(path, bracket) or _verified(BUNDLED_CLIENT_JARS_DIR / name, bracket)):
            continue
        if data is release:
            try:
                _atomic_write_json(snapshot, data)
                if not _is_fresh(manifest) or data != candidates[-1]:
                    _atomic_write_json(manifest, data)
            except (OSError, ValueError):
                pass
        return data
    return None


def prefetch_client_assets(profiles: list[dict], minecraft_dir: str | Path) -> None:
    """Refresh once per startup, leaving game directories untouched until Play."""
    targets = {(str(p.get("minecraft_version") or p.get("version_id") or ""), str(p.get("loader")).lower())
               for p in profiles if is_client_enabled(p) and str(p.get("loader")).lower() in _SUPPORTED_LOADERS}
    if not targets:
        return
    cache = client_cache_dir(minecraft_dir)
    with _SYNC_LOCK:
        release = _fetch_release(requests.get, REMOTE_RELEASE_BASE)
        if not release or cache is None:
            return
        cache.mkdir(parents=True, exist_ok=True)
        for version, loader in sorted(targets):
            _sync_target(version, loader, cache, release, requests.get, REMOTE_RELEASE_BASE)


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
    """Resolve the latest verified target, falling back to local assets on failure."""
    if not loader or loader.strip().lower() not in _SUPPORTED_LOADERS or not mc_version:
        return None, None
    cache = cache_dir if cache_dir is not None else client_cache_dir(minecraft_dir)
    if cache is None or not parse_mc_version(mc_version):
        return None, None
    base = release_base.rstrip("/")
    getter = (http_get or requests.get) if online_available else None
    try:
        with _SYNC_LOCK:
            cache.mkdir(parents=True, exist_ok=True)
            manifest = cache / "brackets.json"
            data = load_brackets(manifest)
            if getter and (not _is_fresh(manifest) or not _valid_release(data)):
                data = _fetch_release(getter, base)
            return _sync_target(mc_version, loader, cache, data, getter, base), cache
    except OSError:
        return None, None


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
    if len(data) > 1_048_576:
        raise ValueError("Wisc Client configuration exceeds the supported size limit")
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
    config_path = Path(game_dir) / "config" / CLIENT_CONFIG_FILENAME
    previous = _read_client_config(config_path)

    merged_modules = DEFAULT_CLIENT_MODULES.copy()
    previous_modules = previous.get("modules")
    saved_module_ids: set[str] = set()
    if isinstance(previous_modules, dict):
        saved_values = {
            key: value for key, value in previous_modules.items()
            if isinstance(key, str) and isinstance(value, bool)
        }
        merged_modules.update(saved_values)
        saved_module_ids = set(saved_values)
    if isinstance(settings, dict) and isinstance(settings.get("wisc_client_modules"), dict):
        for key, value in settings["wisc_client_modules"].items():
            if key in merged_modules and key not in saved_module_ids and isinstance(value, bool):
                merged_modules[key] = value
    if isinstance(profile, dict) and isinstance(profile.get("wisc_client_modules"), dict):
        for key, value in profile["wisc_client_modules"].items():
            if key in merged_modules and key not in saved_module_ids and isinstance(value, bool):
                merged_modules[key] = value

    from wisc.core import storage
    from wisc.core.themes import get_theme, get_theme_names

    theme_name = storage.load_theme_choice(get_theme_names())
    theme_colors = get_theme(theme_name)
    resolved_settings = settings if isinstance(settings, dict) else storage.load_settings()
    appearance = _client_appearance(resolved_settings)

    # The launcher uses one near-black glass palette across all selectable
    # themes. Selected themes supply action, selection, and keyboard-focus color.
    theme_payload = _merge_client_section(previous.get("theme"), {
        "contractVersion": 1,
        "name": theme_name,
    })
    theme_payload["colors"] = _merge_client_section(theme_payload.get("colors"), {
        "surface": "#0B0D0A",
        "card": "#20251D",
        "text": "#F1F5EC",
        "muted": "#B1BAAD",
        "accent": theme_colors["btn_primary"],
        "accentText": theme_colors["btn_primary_text"],
        "hover": "#262923",
        "pressed": "#161A14",
        "focus": theme_colors["btn_primary"],
    })
    theme_payload["appearance"] = _merge_client_section(theme_payload.get("appearance"), appearance)

    account = _merge_client_section(previous.get("account"), {
        "username": _bounded_text(username, "Player", 64),
        "type": _bounded_text(account_type, "offline", 32),
        "uuid": _bounded_text(account_uuid, "", 64),
    })
    bridge = _merge_client_section(previous.get("bridge"), {
        "port": _valid_bridge_port(bridge_port),
        "tokenFile": _bounded_text(str(bridge_token_file) if bridge_token_file else "", "", 2048),
    })

    payload = dict(previous)
    previous_schema = previous.get("schema")
    schema_version = (
        max(2, int(previous_schema))
        if isinstance(previous_schema, int) and not isinstance(previous_schema, bool)
        else 2
    )
    payload.update({
        "schema": schema_version,
        "enabled": bool(enabled),
        "account": account,
        "modules": merged_modules,
        "bridge": bridge,
        "theme": theme_payload,
    })
    _atomic_write_json(config_path, payload)
    return config_path


def _read_client_config(config_path: Path) -> dict:
    if not config_path.is_file():
        return {}
    try:
        size = config_path.stat().st_size
        if size > _MAX_CLIENT_CONFIG_BYTES:
            raise ValueError("Existing Wisc Client configuration is too large to update safely")
        raw = config_path.read_bytes()
        if len(raw) > _MAX_CLIENT_CONFIG_BYTES:
            raise ValueError("Existing Wisc Client configuration is too large to update safely")
        saved = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        _backup_corrupt_client_config(config_path)
        return {}
    except OSError:
        raise
    if not isinstance(saved, dict):
        _backup_corrupt_client_config(config_path)
        return {}

    schema = saved.get("schema")
    if type(schema) is not int or schema not in (1, 2):
        raise ValueError("Existing Wisc Client configuration has an unsupported schema and was preserved")
    return saved


_MAX_CLIENT_CONFIG_BYTES = 1_048_576


def _backup_corrupt_client_config(config_path: Path) -> Path:
    """Keep a bounded copy before replacing malformed client configuration."""
    raw = config_path.read_bytes()
    if len(raw) > _MAX_CLIENT_CONFIG_BYTES:
        raise ValueError("Malformed Wisc Client configuration is too large to back up safely")
    backup_path = config_path.with_name(f"{config_path.name}.corrupt-{time.time_ns()}")
    with backup_path.open("xb") as backup:
        backup.write(raw)
        backup.flush()
        os.fsync(backup.fileno())
    return backup_path


def _merge_client_section(previous: object, updates: dict) -> dict:
    merged = dict(previous) if isinstance(previous, dict) else {}
    merged.update(updates)
    return merged


def _bounded_text(value: object, fallback: str, maximum: int) -> str:
    text = value if isinstance(value, str) else fallback
    return text[:maximum]


def _valid_bridge_port(value: int | None) -> int:
    try:
        port = int(value) if value else 0
    except (TypeError, ValueError, OverflowError):
        return 0
    return port if 0 <= port <= 65535 else 0


def _client_appearance(settings: dict) -> dict:
    opacity_offsets = {"Clearer": -0.12, "Balanced": 0.0, "More opaque": 0.17, "Darker": 0.28}
    corner_scales = {"Compact": 0.72, "Rounded": 1.0, "Rounder": 1.32}
    border_widths = {"Off": 0.0, "Thin": 1.0, "Medium": 1.25, "Thick": 1.65}
    opacity = max(0.0, min(1.0, 0.62 + opacity_offsets.get(str(settings.get("glass_opacity")), 0.17)))
    return {
        "glassOpacity": opacity,
        "cornerScale": corner_scales.get(str(settings.get("glass_corners")), 1.32),
        "borderWidth": border_widths.get(str(settings.get("glass_border")), 1.25),
        "reduceMotion": settings.get("reduce_motion") is True,
    }


def is_client_enabled(profile: dict | None = None) -> bool:
    """Only profiles explicitly created with Wisc Client require the companion."""
    return isinstance(profile, dict) and profile.get("wisc_client_enabled") is True


def is_fps_boost_enabled(profile: dict | None = None) -> bool:
    """The optional FPS mod preset belongs to an individual Wisc profile."""
    return is_client_enabled(profile) and profile.get("wisc_client_fps_boost") is True
