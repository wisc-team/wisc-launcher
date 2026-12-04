"""Non-interactive pre-launch diagnostics, config sanitization, and mod quarantine."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile
from typing import Callable

RENDER_COMPAT_SETTINGS: dict[str, dict[str, object]] = {
    "entityculling.json": {
        "skipEntityCulling": True,
        "skipBlockEntityCulling": True,
        "blockEntityFrustumCulling": False,
        "tickCulling": False,
    },
    "immediatelyfast.json": {"enhanced_batching": False},
}
RENDER_COMPAT_BACKUP = "wisc-rendering-compat-backup.json"


@dataclass
class DoctorReport:
    fixes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    quarantined_mods: list[str] = field(default_factory=list)
    needs_version_repair: bool = False


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wisc-doc-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def sanitize_entityculling_config(game_dir: str | os.PathLike) -> bool:
    """Remove null or empty entries from EntityCulling lists that crash on tick."""
    config_path = Path(game_dir) / "config" / "entityculling.json"
    if not config_path.is_file():
        return False
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False

    changed = False
    for key in ("blockEntityWhitelist", "entityWhitelist", "tickExclusions"):
        value = raw.get(key)
        if isinstance(value, list):
            cleaned = [
                item for item in value
                if isinstance(item, str) and item.strip()
            ]
            if len(cleaned) != len(value):
                raw[key] = cleaned
                changed = True
    if changed:
        _atomic_write_json(config_path, raw)
    return changed


def sanitize_known_broken_configs(game_dir: str | os.PathLike) -> list[str]:
    """Repair known crash-inducing mod config entries before launch."""
    fixes: list[str] = []
    try:
        if sanitize_entityculling_config(game_dir):
            fixes.append("Removed invalid empty entries from config/entityculling.json")
    except OSError:
        pass
    return fixes


def apply_render_compat(game_dir: str | os.PathLike, *, restore: bool = False) -> list[str]:
    """Opt-in reversible rendering compatibility toggles for EntityCulling and ImmediatelyFast."""
    config_dir = Path(game_dir) / "config"
    backup_path = config_dir / RENDER_COMPAT_BACKUP
    if restore and not backup_path.exists():
        return []
    backup: dict = {}
    if backup_path.exists():
        loaded = json.loads(backup_path.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            raise ValueError("Rendering compatibility backup is invalid.")
        backup = loaded

    targets: dict[str, dict] = {}
    for filename in RENDER_COMPAT_SETTINGS:
        path = config_dir / filename
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError(f"{filename} must contain a JSON object.")
            targets[filename] = data

    changes: dict[str, dict] = {}
    for filename, data in targets.items():
        saved = backup.get(filename, {})
        if not isinstance(saved, dict):
            raise ValueError("Rendering compatibility backup is invalid.")
        updated = dict(data)
        for key, value in RENDER_COMPAT_SETTINGS[filename].items():
            if restore:
                old = saved.get(key)
                if old is None or key not in data or data[key] != value:
                    continue
                if not isinstance(old, dict) or not isinstance(old.get("present"), bool):
                    raise ValueError("Rendering compatibility backup is invalid.")
                if old["present"]:
                    updated[key] = old.get("value")
                else:
                    updated.pop(key, None)
            else:
                if key not in data:
                    continue
                if key not in saved:
                    saved[key] = {"present": True, "value": data[key]}
                updated[key] = value
        if updated != data:
            changes[filename] = updated
        if not restore and saved:
            backup[filename] = saved

    if not restore and changes:
        _atomic_write_json(backup_path, backup)
    for filename, data in changes.items():
        _atomic_write_json(config_dir / filename, data)
    if restore and backup_path.exists():
        backup_path.unlink()
    return list(changes)


def quarantine_corrupt_mods(game_dir: str | os.PathLike) -> list[str]:
    """Move 0-byte or unreadable .jar files out of mods/ so the JVM does not crash."""
    mods_dir = Path(game_dir) / "mods"
    if not mods_dir.is_dir():
        return []
    quarantine_dir = mods_dir / ".quarantine"
    quarantined: list[str] = []
    try:
        entries = list(mods_dir.iterdir())
    except OSError:
        return []

    for entry in entries:
        if not entry.is_file() or entry.suffix.lower() != ".jar":
            continue
        corrupt = False
        try:
            if entry.stat().st_size == 0 or not zipfile.is_zipfile(entry):
                corrupt = True
        except OSError:
            corrupt = True
        if not corrupt:
            continue
        try:
            quarantine_dir.mkdir(parents=True, exist_ok=True)
            dest = quarantine_dir / entry.name
            if dest.exists():
                dest = quarantine_dir / f"{entry.stem}.corrupt{entry.suffix}"
            shutil.move(str(entry), str(dest))
            quarantined.append(entry.name)
        except OSError:
            continue
    return quarantined


def run_prelaunch_doctor(
    target: dict,
    *,
    game_dir: str | os.PathLike,
    installed_ids: set[str] | None = None,
    verify_version_fn: Callable[[str], bool] | None = None,
) -> DoctorReport:
    """Run fast, non-interactive pre-launch repairs and integrity checks."""
    report = DoctorReport()
    game_path = Path(game_dir)

    report.fixes.extend(sanitize_known_broken_configs(game_path))
    quarantined = quarantine_corrupt_mods(game_path)
    if quarantined:
        report.quarantined_mods.extend(quarantined)
        report.fixes.append(
            f"Quarantined corrupted mod JAR(s) to mods/.quarantine: {', '.join(quarantined)}"
        )

    loader = str(target.get("loader") or "Vanilla").strip().lower()
    if loader == "vanilla":
        mods_dir = game_path / "mods"
        if mods_dir.is_dir():
            try:
                active_jars = [
                    e.name for e in mods_dir.iterdir()
                    if e.is_file() and e.suffix.lower() == ".jar"
                ]
            except OSError:
                active_jars = []
            if active_jars:
                report.warnings.append(
                    f"Vanilla profile has {len(active_jars)} mod JAR(s) in mods/ that will not load without Fabric/Forge/NeoForge/Quilt."
                )

    version_id = str(target.get("version_id") or "").strip()
    if (
        version_id
        and installed_ids is not None
        and version_id in installed_ids
        and verify_version_fn is not None
    ):
        try:
            if not verify_version_fn(version_id):
                report.needs_version_repair = True
                report.warnings.append(
                    f"Installed version {version_id} failed integrity verification and needs repair."
                )
        except Exception:
            pass

    return report
