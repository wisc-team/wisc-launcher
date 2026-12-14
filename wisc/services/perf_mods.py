"""Auto-compatible FPS performance mod stack for Wisc Client.

Dynamically resolves compatible Modrinth builds for the target Minecraft
version and loader via ``ModManager`` and ``ModrinthClient``, while respecting
existing renderers/logic mods, VulkanMod compatibility, and per-instance user
opt-outs. Network or version-availability gaps never block a game launch.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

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

REMOVED_PERF_MODS_FILE = ".wisc-removed-perf-mods.json"


@dataclass(frozen=True)
class PerfSyncResult:
    installed: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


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
    candidates = candidate_perf_mods(loader)
    if not candidates:
        return PerfSyncResult()

    mod_manager = manager if manager is not None else ModManager(game_dir)
    mod_client = client if client is not None else ModrinthClient()
    local_mods = mod_manager.list_mods()
    installed_ids = _installed_identities(local_mods)
    for mod in local_mods:
        pid = getattr(mod, "project_id", None)
        if pid:
            installed_ids.add(str(pid).strip().lower())
    opted_out = load_removed_perf_mods(game_dir)

    installed: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []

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
                loader,
                loader_version=loader_version,
            )
            if plan.versions:
                mod_manager.install(mod_client, plan, progress=progress or (lambda _msg: None))
                installed.append(slug)
                installed_ids.add(slug)
                installed_ids.add(project_id.lower())
            else:
                skipped.append(slug)
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return PerfSyncResult(
        installed=tuple(installed),
        skipped=tuple(skipped),
        errors=tuple(errors),
    )
