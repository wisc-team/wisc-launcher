"""Crash log classification, actionable triage, and redacted diagnostic bundles."""

from __future__ import annotations

from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import platform
import re
import sys
import zipfile
from typing import Iterable, Sequence

from wisc.core.credentials import redact_credentials

MAX_LOG_READ_BYTES = 200_000
EVIDENCE_MAX_LINES = 30
EVIDENCE_MAX_CHARS = 2_400

_MARKERS = (
    "exception",
    "error",
    "caused by",
    "failed",
    "missing",
    "requires",
    "incompatible",
    "duplicate",
    "outofmemory",
    "unrecognized",
    "unsupported",
    "corrupt",
    "glfw",
    "glx",
    "opengl",
    "inputconstants.iskeydown",
    "keymapping.setall",
    "mixin",
    "symbol lookup",
    "lzma",
    "mod",
)


@dataclass(frozen=True)
class CrashRule:
    category: str
    patterns: tuple[str, ...]
    summary: str
    action: str


_RULES: tuple[CrashRule, ...] = (
    CrashRule(
        category="controls",
        patterns=(
            r"indexoutofboundsexception[\s\S]{0,1200}?inputconstants\.iskeydown\("
            r"[\s\S]{0,250}?keymapping\.setall\(",
        ),
        summary="Minecraft tried to read an invalid key binding while returning to the game.",
        action="If you use Wisc Client, update it and relaunch. Otherwise check your key bindings in Controls.",
    ),
    CrashRule(
        category="installation",
        patterns=(
            r"resolutionexception:\s*modules .+ export package",
            r"could not find or load main class (?:net\.minecraft|net\.fabricmc|cpw\.mods|org\.quiltmc)",
            r"missing client jar",
            r"corrupt(?:ed)? (?:version|client) (?:json|jar)",
        ),
        summary="Minecraft installation files or Java module packages are incomplete or damaged.",
        action="Run Repair on this profile in Library, then launch again.",
    ),
    CrashRule(
        category="memory",
        patterns=(
            r"outofmemoryerror",
            r"java heap space",
            r"gc overhead limit",
            r"unable to allocate",
            r"not enough memory",
        ),
        summary="Minecraft ran out of allocated memory (RAM).",
        action="Increase RAM in Options > Java & Performance, close heavy background apps, and lower render distance.",
    ),
    CrashRule(
        category="java",
        patterns=(
            r"unsupportedclassversionerror",
            r"class file version",
            r"requires (?:java|jdk)",
            r"java \d+.* required",
            r"wrong version of java",
            r"no java runtime",
            r"lzmadecompressor.*flush",
            r"winerror 2",
        ),
        summary="Minecraft could not start with the selected Java runtime.",
        action="Switch Java to Automatic in Options > Java & Performance (or choose the matching Java version) and relaunch.",
    ),
    CrashRule(
        category="jvm",
        patterns=(
            r"unrecognized (?:vm )?option",
            r"could not create the java virtual machine",
            r"could not find or load main class",
            r"invalid maximum heap size",
            r"invalid initial heap size",
        ),
        summary="An invalid JVM argument prevented Java from starting.",
        action="Clear or check custom JVM arguments in Options > Java & Performance and the profile settings.",
    ),
    CrashRule(
        category="graphics",
        patterns=(
            r"glx:\s*no glxfbconfigs returned",
            r"glx:\s*failed to find a suitable glxfbconfig",
            r"symbol lookup error:.*rl_trim_arg_from_keyseq",
            r"pixel format not accelerated",
            r"failed to create window",
            r"glfw error",
            r"(?:opengl|vulkan|wgpu) (?:error|failure|initialization failed|is not supported)",
            r"(?:failed to|could not|unable to|does not support|unsupported) [^\n]{0,80}?\b(?:opengl|vulkan|wgpu)\b",
            r"org\.lwjgl\.lwjglexception",
        ),
        summary="The graphics driver or OpenGL/GLX window system could not initialize Minecraft's window.",
        action="Update your GPU drivers, close overlays, and on Linux ensure native OpenGL/Mesa drivers are available.",
    ),
    CrashRule(
        category="mods",
        patterns=(
            r"incompatible mod set",
            r"mod resolution",
            r"duplicate mod",
            r"found duplicate",
            r"missing or unsupported mandatory dependenc",
            r"requires .* which is missing",
            r"mixin apply failed",
            r"mixin.*(?:failed|exception)",
            r"injectionerror",
            r"nosuchmethoderror",
            r"abstractmethoderror",
            r"illegalaccesserror",
            r"invalid or corrupted jarfile",
            r"invalid loc header",
            r"error in opening zip file",
        ),
        summary="One or more mods failed to load due to a missing dependency, conflict, or corrupted JAR.",
        action="Check the Mods tab for version/loader mismatches or disable recently added mods.",
    ),
    CrashRule(
        category="network",
        patterns=(
            r"httpclienterrorexception",
            r"unknownhostexception",
            r"sockettimeoutexception",
            r"connection reset",
            r"http 429",
            r"http 5\d\d",
            r"sslhandshakeexception",
        ),
        summary="A network or CDN error interrupted downloading or authentication.",
        action="Check your internet connection or VPN/firewall and retry in a few moments.",
    ),
)

_MOD_HINT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Mod ['\"]([A-Za-z0-9_.-]{2,64})['\"]"),
    re.compile(r"mods[/\\]([A-Za-z0-9_.+()-]+\.jar)", re.IGNORECASE),
    re.compile(r"from mod ([A-Za-z0-9_.-]{2,64})"),
)


@dataclass
class CrashDiagnosis:
    category: str
    summary: str
    action: str
    return_code: int | None = None
    source: str = ""
    implicated_mods: tuple[str, ...] = ()
    evidence_tail: str = ""

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["implicated_mods"] = list(self.implicated_mods)
        return data


def _read_tail(path: Path, max_bytes: int = MAX_LOG_READ_BYTES) -> str:
    try:
        with path.open("rb") as handle:
            try:
                handle.seek(-max_bytes, os.SEEK_END)
            except OSError:
                handle.seek(0)
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _newest_crash_report(game_dir: Path) -> Path | None:
    crash_dir = game_dir / "crash-reports"
    if not crash_dir.is_dir():
        return None
    candidates: list[tuple[float, Path]] = []
    try:
        for entry in crash_dir.iterdir():
            if entry.is_file() and entry.suffix.lower() in (".txt", ".log"):
                try:
                    candidates.append((entry.stat().st_mtime, entry))
                except OSError:
                    continue
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _extract_implicated_mods(text: str) -> tuple[str, ...]:
    found: list[str] = []
    seen: set[str] = set()
    for pattern in _MOD_HINT_PATTERNS:
        for match in pattern.finditer(text):
            mod_name = match.group(1).strip()
            low = mod_name.lower()
            if low in ("minecraft", "java", "fabricloader", "forge", "neoforge", "quilt"):
                continue
            if low not in seen:
                seen.add(low)
                found.append(mod_name)
                if len(found) >= 5:
                    return tuple(found)
    return tuple(found)


def _extract_evidence_tail(text: str, sensitive: Sequence[str] = ()) -> str:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    interesting = [
        line for line in lines
        if any(marker in line.lower() for marker in _MARKERS)
    ]
    selected = interesting[-EVIDENCE_MAX_LINES:] if interesting else lines[-EVIDENCE_MAX_LINES:]
    joined = "\n".join(selected)
    if len(joined) > EVIDENCE_MAX_CHARS:
        joined = joined[-EVIDENCE_MAX_CHARS:]
    return redact_credentials(joined, sensitive)


def analyze_crash(
    game_dir: str | os.PathLike,
    *,
    minecraft_dir: str | os.PathLike | None = None,
    session_log_path: str | os.PathLike | None = None,
    log_tail: Iterable[str] | str | None = None,
    return_code: int | None = None,
    sensitive_values: Sequence[str] = (),
) -> CrashDiagnosis:
    """Inspect crash reports, game logs, and launcher logs to classify a failure."""
    game_path = Path(game_dir)
    mc_path = Path(minecraft_dir) if minecraft_dir else game_path

    sources: list[tuple[str, str]] = []
    # A previous crash report can outlive many sessions. Prefer this run's output.
    if session_log_path:
        sess_path = Path(session_log_path)
        if sess_path.is_file():
            text = _read_tail(sess_path)
            if text:
                sources.append((str(sess_path), text))

    if log_tail:
        tail_text = "\n".join(log_tail) if not isinstance(log_tail, str) else log_tail
        if tail_text.strip():
            sources.append(("live-output", tail_text))

    for path in (_newest_crash_report(game_path), game_path / "logs" / "latest.log"):
        if path is None:
            continue
        text = _read_tail(path)
        if text:
            sources.append((str(path), text))

    if not sources:
        wisc_log = mc_path / "logs" / "wisc.log"
        text = _read_tail(wisc_log)
        if text:
            sources.append((str(wisc_log), text))

    for source, text in sources:
        lowered = text.lower()
        for rule in _RULES:
            if any(re.search(pattern, lowered) for pattern in rule.patterns):
                return CrashDiagnosis(
                    category=rule.category,
                    summary=rule.summary,
                    action=rule.action,
                    return_code=return_code,
                    source=source,
                    implicated_mods=_extract_implicated_mods(text) if rule.category == "mods" else (),
                    evidence_tail=_extract_evidence_tail(text, sensitive_values),
                )

    return CrashDiagnosis(
        category="unknown",
        summary=(
            f"Minecraft exited unexpectedly (code {return_code})."
            if return_code is not None
            else "Minecraft exited unexpectedly."
        ),
        action="Export a Diagnostic Bundle from the Logs window to inspect the full logs and crash report.",
        return_code=return_code,
        source=sources[0][0] if sources else "",
        evidence_tail=_extract_evidence_tail(sources[0][1], sensitive_values) if sources else "",
    )


def format_crash_notice(
    diagnosis: CrashDiagnosis,
    profile_name: str,
    return_code: int,
) -> tuple[str, str]:
    """Return a concise (title, message) pair suitable for a toast or notice banner."""
    title = f"{profile_name} Crashed ({diagnosis.category.title()})"
    parts = [diagnosis.summary]
    if diagnosis.implicated_mods:
        parts.append(f"Possible mods: {', '.join(diagnosis.implicated_mods[:3])}.")
    parts.append(diagnosis.action)
    if return_code:
        parts.append(f"(Exit code {return_code})")
    return title, " ".join(parts)


def build_diagnostic_bundle(
    output_zip_path: str | os.PathLike,
    *,
    game_dir: str | os.PathLike,
    minecraft_dir: str | os.PathLike | None = None,
    session_log_path: str | os.PathLike | None = None,
    profile: dict | None = None,
    settings: dict | None = None,
    return_code: int | None = None,
    sensitive_values: Sequence[str] = (),
) -> Path:
    """Write a redacted diagnostic ZIP containing system info, diagnosis, and logs."""
    game_path = Path(game_dir)
    mc_path = Path(minecraft_dir) if minecraft_dir else game_path
    out_path = Path(output_zip_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    diagnosis = analyze_crash(
        game_path,
        minecraft_dir=mc_path,
        session_log_path=session_log_path,
        return_code=return_code,
        sensitive_values=sensitive_values,
    )

    safe_profile = {
        key: (profile or {}).get(key)
        for key in ("id", "name", "version_id", "minecraft_version", "loader", "loader_version", "is_instance")
        if (profile or {}).get(key) is not None
    }
    safe_settings = {
        key: (settings or {}).get(key)
        for key in ("ram_mb", "jvm_preset", "java_path", "allow_newer_java", "fullscreen", "prefer_dedicated_gpu")
        if (settings or {}).get(key) is not None
    }
    system_info = {
        "os": platform.platform(),
        "system": sys.platform,
        "python": sys.version.split()[0],
        "frozen": bool(getattr(sys, "frozen", False)),
        "profile": safe_profile,
        "settings": safe_settings,
        "return_code": return_code,
    }

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("system_info.json", redact_credentials(json.dumps(system_info, indent=2), sensitive_values))
        archive.writestr("diagnosis.json", json.dumps(diagnosis.to_dict(), indent=2))

        files_to_bundle: list[tuple[str, Path]] = []
        newest_report = _newest_crash_report(game_path)
        if newest_report is not None:
            files_to_bundle.append((f"crash-reports/{newest_report.name}", newest_report))
        latest_log = game_path / "logs" / "latest.log"
        if latest_log.is_file():
            files_to_bundle.append(("logs/latest.log", latest_log))
        if session_log_path:
            sess = Path(session_log_path)
            if sess.is_file():
                files_to_bundle.append((f"logs/{sess.name}", sess))
        wisc_log = mc_path / "logs" / "wisc.log"
        if wisc_log.is_file():
            files_to_bundle.append(("logs/wisc.log", wisc_log))

        for arcname, file_path in files_to_bundle:
            content = _read_tail(file_path, max_bytes=1_000_000)
            if content:
                archive.writestr(arcname, redact_credentials(content, sensitive_values))

    return out_path
