"""Auto-compatible FPS performance mod stack for Wisc Client.

Dynamically resolves compatible Modrinth builds for the target Minecraft
version and loader via ``ModManager`` and ``ModrinthClient``, while respecting
existing renderers/logic mods, VulkanMod compatibility, and per-instance user
opt-outs. Network or version-availability gaps never block a game launch.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
import threading

from wisc.mods.manager import ModManager, ModrinthClient, jar_base_name

# (slug, modrinth_project_id, display_name)
FABRIC_PERF_MODS: tuple[tuple[str, str, str], ...] = (
    ("sodium", "AANobbMI", "Sodium"),
    ("lithium", "gvQqBUqZ", "Lithium"),
    ("immediatelyfast", "5ZwdcRci", "ImmediatelyFast"),
    ("entityculling", "NNAgCjsB", "Entity Culling"),
    ("ferrite-core", "uXXizFIs", "FerriteCore"),
    ("modernfix", "nmDcB62a", "ModernFix"),
)

_EMBEDDIUM = ("embeddium", "sk9rgfiA", "Embeddium")
_FERRITE_CORE = ("ferrite-core", "uXXizFIs", "FerriteCore")
_MODERNFIX = ("modernfix", "nmDcB62a", "ModernFix")

_RENDERER_SLUGS = frozenset({"sodium", "embeddium", "rubidium", "optifine", "vulkanmod"})
_LOGIC_SLUGS = frozenset({"lithium", "canary", "radium"})
_VULKAN_SKIP_SLUGS = frozenset({"sodium", "embeddium", "immediatelyfast"})
FABRIC_API_PROJECT_ID = "P7dR8mNP"

REMOVED_PERF_MODS_FILE = ".wisc-removed-perf-mods.json"
AUTO_PERF_MODS_FILE = ".wisc-auto-fps-mods.json"
_AUTO_PERF_STATE_LOCK = threading.RLock()


@dataclass(frozen=True)
class PerfSyncResult:
    installed: tuple[str, ...] = ()
    enabled: tuple[str, ...] = ()
    disabled: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def _auto_perf_path(game_dir: Path) -> Path:
    return Path(game_dir) / AUTO_PERF_MODS_FILE


def _load_auto_perf_state(game_dir: Path) -> dict:
    try:
        data = json.loads(_auto_perf_path(game_dir).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        data = {}
    if not isinstance(data, dict) or data.get("schema") != 1:
        return {"schema": 1, "enabled": False, "mods": {}}
    mods = data.get("mods")
    return {
        "schema": 1,
        "enabled": data.get("enabled") is True,
        "mods": mods if isinstance(mods, dict) else {},
    }


def _save_auto_perf_state(game_dir: Path, state: dict) -> None:
    path = _auto_perf_path(game_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".wisc-fps-", suffix=".tmp", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"))
            tmp.flush()
            os.fsync(tmp.fileno())
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _auto_perf_records(state: dict) -> dict[str, dict]:
    allowed = {slug: project_id.lower() for slug, project_id, _ in (
        *FABRIC_PERF_MODS, _EMBEDDIUM,
    )}
    records = {}
    for slug, record in state["mods"].items():
        if (slug not in allowed or not isinstance(record, dict)
                or str(record.get("project_id", "")).lower() != allowed[slug]
                or not isinstance(record.get("filename"), str)
                or not isinstance(record.get("sha512"), str)
                or len(record["sha512"]) != 128
                or any(char not in "0123456789abcdef" for char in record["sha512"].lower())):
            continue
        records[slug] = {
            "project_id": allowed[slug],
            "filename": record["filename"],
            "sha512": record["sha512"].lower(),
            "disabled_by_option": record.get("disabled_by_option") is True,
        }
    return records


def _find_owned_mod(manager: ModManager, record: dict, local_mods: list) -> object | None:
    from wisc.mods.manager import jar_base_name

    for mod in local_mods:
        if (jar_base_name(mod.filename).casefold() == record["filename"].casefold()
                and str(mod.project_id).lower() == record["project_id"]):
            try:
                if manager.describe_mod(mod.filename)["sha512"].lower() == record["sha512"]:
                    return mod
            except (OSError, ValueError, KeyError):
                return None
    return None


def reconcile_auto_perf_mods(
    game_dir: Path,
    enabled: bool,
    *,
    manager: ModManager | None = None,
) -> PerfSyncResult:
    """Apply profile FPS Boost transitions to files this feature installed.

    Files are changed only on an option transition and only while the filename,
    Modrinth project, and SHA-512 still match the recorded managed download.
    Manually installed, replaced, or subsequently edited mods stay untouched.
    """
    with _AUTO_PERF_STATE_LOCK:
        return _reconcile_auto_perf_mods(game_dir, enabled, manager=manager)


def _reconcile_auto_perf_mods(
    game_dir: Path,
    enabled: bool,
    *,
    manager: ModManager | None = None,
) -> PerfSyncResult:
    state = _load_auto_perf_state(game_dir)
    records = _auto_perf_records(state)
    was_enabled = state["enabled"]
    enabled = bool(enabled)
    if was_enabled == enabled:
        return PerfSyncResult()

    if not records:
        state["enabled"] = enabled
        state["mods"] = records
        _save_auto_perf_state(game_dir, state)
        return PerfSyncResult()
    mod_manager = manager if manager is not None else ModManager(game_dir)
    local_mods = mod_manager.list_mods()
    changed: list[str] = []
    errors: list[str] = []
    for slug, record in tuple(records.items()):
        mod = _find_owned_mod(mod_manager, record, local_mods)
        if mod is None:
            records.pop(slug, None)
            state["mods"] = records
            _save_auto_perf_state(game_dir, state)
            continue
        should_change = (not enabled and mod.enabled) or (enabled and record["disabled_by_option"] and not mod.enabled)
        if should_change:
            try:
                mod_manager.set_enabled(mod.filename, enabled)
            except Exception as exc:
                errors.append(f"{mod.name}: {exc}")
                continue
            record["disabled_by_option"] = not enabled
            changed.append(mod.name)
        elif enabled and record["disabled_by_option"]:
            record["disabled_by_option"] = False
        state["mods"] = records
        _save_auto_perf_state(game_dir, state)
    if not errors:
        state["enabled"] = enabled
        state["mods"] = records
        _save_auto_perf_state(game_dir, state)
    return PerfSyncResult(
        enabled=tuple(changed) if enabled else (),
        disabled=tuple(changed) if not enabled else (),
        errors=tuple(errors),
    )


def candidate_perf_mods(loader: str | None) -> tuple[tuple[str, str, str], ...]:
    """Return ordered ``(slug, project_id, label)`` candidates for *loader*."""
    normalized = str(loader or "").strip().lower()
    if normalized in {"fabric", "quilt"}:
        return FABRIC_PERF_MODS
    if normalized == "forge":
        return (_EMBEDDIUM, _FERRITE_CORE, _MODERNFIX)
    if normalized == "neoforge":
        return (FABRIC_PERF_MODS[0], _FERRITE_CORE, _MODERNFIX)
    return ()


def _installed_identities(local_mods: list) -> set[str]:
    identities: set[str] = set()
    for mod in local_mods:
        for attr in ("project_id", "slug", "name", "mod_id"):
            value = getattr(mod, attr, None)
            if value:
                identities.add(str(value).strip().lower())
        filename = getattr(mod, "filename", None)
        if filename:
            identities.add(jar_base_name(str(filename)).lower())
    return identities


def load_removed_perf_mods(game_dir: Path) -> set[str]:
    """Read per-instance opted-out performance mod slugs."""
    path = Path(game_dir) / REMOVED_PERF_MODS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return set()
    if not isinstance(data, list):
        return set()
    return {str(item).strip().lower() for item in data if str(item).strip()}


def save_removed_perf_mods(game_dir: Path, slugs: set[str]) -> None:
    """Persist per-instance opted-out performance mod slugs."""
    path = Path(game_dir) / REMOVED_PERF_MODS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted({str(item).strip().lower() for item in slugs if str(item).strip()})
    path.write_text(json.dumps(ordered, indent=2), encoding="utf-8")


def _equivalent_group(slug: str) -> frozenset[str]:
    if slug in _RENDERER_SLUGS:
        return _RENDERER_SLUGS
    if slug in _LOGIC_SLUGS:
        return _LOGIC_SLUGS
    return frozenset({slug})


def _has_conflict(slug: str, installed_ids: set[str], opted_out: set[str]) -> bool:
    if slug in opted_out:
        return True
    if "vulkanmod" in installed_ids and slug in _VULKAN_SKIP_SLUGS:
        return True
    equivalents = _equivalent_group(slug)
    if any(eq in installed_ids or any(eq in item for item in installed_ids) for eq in equivalents):
        return True
    return False


def ensure_perf_mods(
    game_dir: Path,
    minecraft_version: str,
    loader: str,
    *,
    loader_version: str = "",
    client: ModrinthClient | None = None,
    manager: ModManager | None = None,
    progress=None,
) -> PerfSyncResult:
    """Ensure compatible FPS performance mods are installed for *game_dir*.

    Best-effort and fail-safe: unavailable builds or network errors are recorded
    in ``PerfSyncResult.errors`` without raising.
    """
    normalized_loader = str(loader or "").strip().lower()
    candidates = candidate_perf_mods(normalized_loader)
    if not candidates:
        return PerfSyncResult()

    mod_manager = manager if manager is not None else ModManager(game_dir)
    mod_client = client if client is not None else ModrinthClient()
    transition = reconcile_auto_perf_mods(game_dir, True, manager=mod_manager)
    local_mods = mod_manager.list_mods()
    installed_ids = _installed_identities(local_mods)
    for mod in local_mods:
        pid = getattr(mod, "project_id", None)
        if pid:
            installed_ids.add(str(pid).strip().lower())
    opted_out = load_removed_perf_mods(game_dir)

    installed: list[str] = []
    enabled: list[str] = list(transition.enabled)
    skipped: list[str] = []
    errors: list[str] = list(transition.errors)

    for slug, project_id, label in candidates:
        if project_id.lower() in installed_ids or _has_conflict(slug, installed_ids, opted_out):
            skipped.append(slug)
            continue
        try:
            if progress is not None:
                progress(f"Checking {label} for {minecraft_version}...")
            plan = mod_manager.plan_install(
                mod_client,
                project_id,
                minecraft_version,
                normalized_loader,
                loader_version=loader_version,
            )
            if plan.versions:
                mod_manager.install(mod_client, plan, progress=progress or (lambda _msg: None))
                installed.append(slug)
                installed_ids.add(slug)
                installed_ids.add(project_id.lower())
                managed = next((mod for mod in mod_manager.list_mods()
                                if str(mod.project_id).lower() == project_id.lower()), None)
                if managed is not None:
                    state = _load_auto_perf_state(game_dir)
                    state["enabled"] = True
                    state["mods"] = _auto_perf_records(state)
                    state["mods"][slug] = {
                        "project_id": project_id.lower(),
                        "filename": managed.filename.removesuffix(".disabled"),
                        "sha512": mod_manager.describe_mod(managed.filename)["sha512"].lower(),
                        "disabled_by_option": False,
                    }
                    _save_auto_perf_state(game_dir, state)
            else:
                skipped.append(slug)
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return PerfSyncResult(
        installed=tuple(installed),
        enabled=tuple(enabled),
        skipped=tuple(skipped),
        errors=tuple(errors),
    )


def ensure_fabric_api(
    game_dir: Path,
    minecraft_version: str,
    loader: str,
    *,
    loader_version: str = "",
    client: ModrinthClient | None = None,
    manager: ModManager | None = None,
    progress=None,
) -> PerfSyncResult:
    """Ensure Fabric API is installed for Wisc Client Fabric/Quilt instances."""
    normalized_loader = str(loader or "").strip().lower()
    if normalized_loader not in {"fabric", "quilt"} or not minecraft_version:
        return PerfSyncResult()

    mod_manager = manager if manager is not None else ModManager(game_dir)
    local_mods = mod_manager.list_mods()
    installed_ids = _installed_identities(local_mods)
    if (
        FABRIC_API_PROJECT_ID.lower() in installed_ids
        or "fabric-api" in installed_ids
        or "fabric" in installed_ids
    ):
        return PerfSyncResult(skipped=("fabric-api",))

    mod_client = client if client is not None else ModrinthClient()
    try:
        if progress is not None:
            progress(f"Checking Fabric API for {minecraft_version}...")
        plan = mod_manager.plan_install(
            mod_client,
            FABRIC_API_PROJECT_ID,
            minecraft_version,
            normalized_loader,
            loader_version=loader_version,
        )
        if plan.versions:
            mod_manager.install(mod_client, plan, progress=progress or (lambda _msg: None))
            return PerfSyncResult(installed=("fabric-api",))
        return PerfSyncResult(skipped=("fabric-api",))
    except Exception as exc:
        return PerfSyncResult(errors=(f"Fabric API: {exc}",))
