"""Managed Mojang Java runtimes for Minecraft versions.

The launcher library already prefers ``<minecraft>/runtime/<component>`` when it
builds a launch command, so this module only reports what a version needs and
installs the matching runtime when it is missing.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import zipfile
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import minecraft_launcher_lib
import requests
from minecraft_launcher_lib import runtime as mc_runtime

from wisc.core import net as core_net
from wisc.core.storage import get_data_dir

# Loader profiles inherit their Java requirement from the parent version JSON.
_MAX_INHERIT_DEPTH = 4
_RELEASE_VERSION = re.compile(r'^JAVA_VERSION="([^"]+)"', re.MULTILINE)
_PROBE_VERSION = re.compile(r'version "([^"]+)"')

_major_cache: dict[str, int | None] = {}
_capabilities_cache: dict[str, dict[str, object]] = {}


def _subprocess_kwargs() -> dict[str, object]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


class RuntimeDownloadCancelled(Exception):
    """Raised when a Java runtime download is cancelled."""


def _minecraft_root(mc_dir: str | os.PathLike | None) -> Path:
    if mc_dir:
        return Path(mc_dir)
    return Path(minecraft_launcher_lib.utils.get_minecraft_directory())


def _version_document(version_id: str, mc_dir: Path) -> dict | None:
    if not version_id:
        return None
    path = mc_dir / "versions" / version_id / f"{version_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def runtime_for_version(
    version_id: str,
    mc_dir: str | os.PathLike | None = None,
) -> tuple[str | None, int | None]:
    """Return the Mojang runtime component and Java major that a version needs."""
    root = _minecraft_root(mc_dir)
    current = str(version_id or "")
    seen: set[str] = set()
    for _ in range(_MAX_INHERIT_DEPTH):
        if not current or current in seen:
            break
        seen.add(current)
        document = _version_document(current, root)
        if document is None:
            break
        info = document.get("javaVersion")
        if isinstance(info, dict):
            component = info.get("component")
            major = info.get("majorVersion")
            if isinstance(component, str) and component and isinstance(major, int):
                return component, major
        parent = document.get("inheritsFrom")
        current = parent if isinstance(parent, str) else ""
    try:
        fallback = mc_runtime.get_version_runtime_information(str(version_id or ""), root)
    except Exception:
        fallback = None
    if fallback:
        return fallback.get("name"), fallback.get("javaMajorVersion")
    return None, None


def runtime_executable(
    component: str | None,
    mc_dir: str | os.PathLike | None = None,
) -> str | None:
    """Return the installed executable for a managed runtime, if any."""
    if not component:
        return None
    try:
        path = mc_runtime.get_executable_path(component, _minecraft_root(mc_dir))
    except Exception:
        return None
    return str(path) if path else None


def installed_runtimes(mc_dir: str | os.PathLike | None = None) -> list[str]:
    """Return the managed runtime component names stored in the game directory."""
    try:
        return list(mc_runtime.get_installed_jvm_runtimes(_minecraft_root(mc_dir)))
    except Exception:
        return []


def _raise_if_cancelled(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeDownloadCancelled("Java runtime download cancelled.")


def ensure_runtime(
    component: str | None,
    mc_dir: str | os.PathLike | None = None,
    callback: dict | None = None,
    cancel_event=None,
) -> str | None:
    """Install ``component`` when missing and return its executable path."""
    if not component:
        return None
    root = _minecraft_root(mc_dir)
    existing = runtime_executable(component, root)
    if existing:
        return existing
    progress = dict(callback or {})

    def guarded(handler: Callable[..., None]) -> Callable[..., None]:
        def run(*args) -> None:
            _raise_if_cancelled(cancel_event)
            handler(*args)
            _raise_if_cancelled(cancel_event)

        return run

    wrapped = {
        name: guarded(progress.get(name, lambda *_: None))
        for name in ("setStatus", "setProgress", "setMax")
    }
    from wisc.services.launcher import append_launcher_log

    append_launcher_log(f"[Java] Installing managed runtime {component}...")
    try:
        mc_runtime.install_jvm_runtime(component, root, wrapped)
    except RuntimeDownloadCancelled:
        append_launcher_log(f"[Java] Cancelled runtime download for {component}")
        raise
    except Exception as error:
        if cancel_event is not None and cancel_event.is_set():
            append_launcher_log(f"[Java] Cancelled runtime download for {component}")
            raise RuntimeDownloadCancelled("Java runtime download cancelled.") from error
        detail = str(error) or error.__class__.__name__
        append_launcher_log(f"[Java] Failed to download runtime {component}: {detail}")
        raise RuntimeError(
            f"Could not download the Java runtime {component}: {detail}"
        ) from error
    exe = runtime_executable(component, root)
    append_launcher_log(f"[Java] Installed runtime {component}: {exe or '<not found>'}")
    return exe


def _parse_major(version: str) -> int | None:
    cleaned = version.strip().strip('"')
    if not cleaned:
        return None
    if cleaned.startswith("1."):
        parts = cleaned.split(".")
        if len(parts) > 1 and parts[1].isdigit():
            return int(parts[1])
        return None
    match = re.match(r"^(\d+)", cleaned)
    return int(match.group(1)) if match else None


def _release_version(java_path: str) -> str | None:
    candidate = Path(java_path)
    for folder in (candidate.parent.parent, candidate.parent):
        try:
            text = (folder / "release").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        match = _RELEASE_VERSION.search(text)
        if match:
            return match.group(1)
    return None


def _probe_version(java_path: str) -> str | None:
    try:
        result = subprocess.run(
            [java_path, "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            **_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = _PROBE_VERSION.search(f"{result.stdout}\n{result.stderr}")
    return match.group(1) if match else None


def _probe_flags(java_path: str, flags: tuple[str, ...]) -> bool:
    try:
        result = subprocess.run(
            [java_path, *flags, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            **_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def java_major(java_path: str | os.PathLike | None) -> int | None:
    """Return the Java feature version, e.g. 8 for 1.8.0_402 and 21 for 21.0.5."""
    text = str(java_path or "").strip()
    if not text:
        return None
    try:
        key = str(Path(text).resolve())
    except OSError:
        key = text
    if key in _major_cache:
        return _major_cache[key]
    major = _parse_major(_release_version(key) or _probe_version(key) or "")
    _major_cache[key] = major
    return major


def probe_jvm_capabilities(java_path: str | os.PathLike | None) -> dict[str, object]:
    """Probe and cache GC/flag support for a Java executable."""
    text = str(java_path or "").strip()
    if not text:
        return {
            "major": None,
            "zgc": False,
            "z_generational": False,
            "shenandoah": False,
            "compact_headers": False,
        }
    try:
        key = str(Path(text).resolve())
    except OSError:
        key = text
    if key in _capabilities_cache:
        return dict(_capabilities_cache[key])

    major = java_major(key)
    zgc = bool(major and major >= 17 and _probe_flags(key, ("-XX:+UseZGC",)))
    z_generational = bool(
        zgc and major and 21 <= major <= 23 and _probe_flags(key, ("-XX:+UseZGC", "-XX:+ZGenerational"))
    )
    shenandoah = bool(major and major >= 12 and _probe_flags(key, ("-XX:+UseShenandoahGC",)))
    compact_headers = bool(
        major
        and major >= 24
        and _probe_flags(key, ("-XX:+UnlockExperimentalVMOptions", "-XX:+UseCompactObjectHeaders"))
    )
    caps: dict[str, object] = {
        "major": major,
        "zgc": zgc,
        "z_generational": z_generational,
        "shenandoah": shenandoah,
        "compact_headers": compact_headers,
    }
    _capabilities_cache[key] = caps
    return dict(caps)


_ADOPTIUM_API = "https://api.adoptium.net/v3"
_ADOPTIUM_LOCKS: dict[int, threading.Lock] = {}
_ADOPTIUM_LOCKS_GUARD = threading.Lock()


def _adoptium_lock(major: int) -> threading.Lock:
    with _ADOPTIUM_LOCKS_GUARD:
        lock = _ADOPTIUM_LOCKS.get(major)
        if lock is None:
            lock = threading.Lock()
            _ADOPTIUM_LOCKS[major] = lock
        return lock


def required_java_major(minecraft_version: str) -> int:
    """Return the minimum Java feature version needed for a Minecraft version."""
    text = str(minecraft_version or "").strip()
    match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        return 21
    first, second, third = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
    if first >= 26:
        return 25
    if first == 1:
        if second >= 21 or (second == 20 and third >= 5):
            return 21
        if second >= 18:
            return 17
        if second == 17:
            return 16
        return 8
    return 21


def adoptium_runtimes_dir() -> Path:
    """Return the directory where Wisc stores auto-downloaded Temurin JREs."""
    return get_data_dir() / "runtimes"


def _java_exe_candidates(bin_dir: Path) -> tuple[Path, ...]:
    if os.name == "nt":
        return (bin_dir / "javaw.exe", bin_dir / "java.exe")
    return (bin_dir / "java",)


def managed_adoptium_executable(major: int) -> str | None:
    """Return the installed Adoptium JRE executable for ``major``, if present."""
    bin_dir = adoptium_runtimes_dir() / str(int(major)) / "bin"
    for candidate in _java_exe_candidates(bin_dir):
        if candidate.is_file():
            return str(candidate)
    return None


def _adoptium_platform() -> dict[str, str]:
    if sys.platform.startswith("win"):
        os_name = "windows"
    elif sys.platform == "darwin":
        os_name = "mac"
    else:
        os_name = "linux"
    machine = (platform.machine() or "").lower()
    if machine in ("arm64", "aarch64"):
        arch = "aarch64"
    elif machine in ("x86", "i386", "i486", "i586", "i686"):
        arch = "x86"
    elif machine in ("", "x64", "x86_64", "amd64"):
        arch = "x64"
    else:
        raise RuntimeError(f"Automatic Java download is unavailable for architecture '{machine}'.")
    return {"os": os_name, "architecture": arch}


def _fetch_adoptium_asset(major: int) -> dict[str, object]:
    params = {
        "image_type": "jre",
        "jvm_impl": "hotspot",
        "vendor": "eclipse",
        **_adoptium_platform(),
    }
    response = core_net.get_with_retry(
        f"{_ADOPTIUM_API}/assets/latest/{int(major)}/hotspot",
        requester=requests.get,
        params=params,
        timeout=(5, 15),
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list) or not data:
        raise RuntimeError(f"Adoptium has no Java {major} JRE for this system.")
    package = data[0].get("binary", {}).get("package", {})
    link = str(package.get("link") or "")
    name = str(package.get("name") or f"temurin-{major}-jre")
    sha256 = str(package.get("checksum") or "").strip().lower()
    size = int(package.get("size") or 0)
    parsed = urlparse(link)
    if parsed.scheme != "https" or not parsed.hostname:
        raise RuntimeError("Adoptium returned an invalid download URL.")
    if not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise RuntimeError("Adoptium returned an invalid SHA-256 checksum.")
    return {"link": link, "name": Path(name).name, "sha256": sha256, "size": size}


def _extract_jre_archive(archive_path: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    name_lower = archive_path.name.lower()
    if name_lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as zf:
            for member in zf.infolist():
                target = (dest_dir / member.filename).resolve()
                if not target.is_relative_to(dest_dir.resolve()):
                    raise RuntimeError("Unsafe path in Java archive.")
            zf.extractall(dest_dir)
    elif name_lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                target = (dest_dir / member.name).resolve()
                if not target.is_relative_to(dest_dir.resolve()):
                    raise RuntimeError("Unsafe path in Java archive.")
            tf.extractall(dest_dir)
    else:
        raise RuntimeError(f"Unsupported Java archive format: {archive_path.name}")

    for child in dest_dir.iterdir():
        if child.is_dir():
            if any(p.is_file() for p in _java_exe_candidates(child / "bin")):
                return child
            mac_home = child / "Contents" / "Home"
            if any(p.is_file() for p in _java_exe_candidates(mac_home / "bin")):
                return mac_home
    if any(p.is_file() for p in _java_exe_candidates(dest_dir / "bin")):
        return dest_dir
    raise RuntimeError("Downloaded Java archive did not contain a bin/java executable.")


def ensure_adoptium_runtime(
    major: int,
    callback: dict | None = None,
    cancel_event=None,
) -> str:
    """Download, verify, and unpack an Eclipse Temurin JRE for ``major``."""
    major = int(major)
    progress = callback or {}
    set_status = progress.get("setStatus", lambda *_: None)
    set_progress = progress.get("setProgress", lambda *_: None)
    set_max = progress.get("setMax", lambda *_: None)

    lock = _adoptium_lock(major)
    while not lock.acquire(timeout=0.25):
        _raise_if_cancelled(cancel_event)
    try:
        existing = managed_adoptium_executable(major)
        if existing and java_major(existing) == major:
            return existing

        _raise_if_cancelled(cancel_event)
        set_status(f"Fetching Java {major} (Eclipse Temurin)...")
        asset = _fetch_adoptium_asset(major)

        runtimes_root = adoptium_runtimes_dir()
        downloads_dir = runtimes_root / ".downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        archive_path = downloads_dir / str(asset["name"])
        part_archive = downloads_dir / f"{asset['name']}.part"

        if not (archive_path.is_file() and hashlib.sha256(archive_path.read_bytes()).hexdigest() == asset["sha256"]):
            set_status(f"Downloading Java {major}...")
            total_size = int(asset["size"] or 0)
            if total_size > 0:
                set_max(total_size)
                set_progress(0)
            resp = core_net.get_with_retry(
                str(asset["link"]),
                requester=requests.get,
                gated=True,
                cancel_event=cancel_event,
                on_cancel=lambda: RuntimeDownloadCancelled("Java runtime download cancelled."),
                stream=True,
                timeout=(10, 30),
            )
            try:
                resp.raise_for_status()
                digest = hashlib.sha256()
                downloaded = 0
                with part_archive.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        _raise_if_cancelled(cancel_event)
                        if not chunk:
                            continue
                        fh.write(chunk)
                        digest.update(chunk)
                        downloaded += len(chunk)
                        if total_size > 0:
                            set_progress(min(downloaded, total_size))
                if digest.hexdigest() != asset["sha256"]:
                    part_archive.unlink(missing_ok=True)
                    raise RuntimeError(f"Java {major} download failed SHA-256 verification.")
                os.replace(part_archive, archive_path)
            except Exception:
                part_archive.unlink(missing_ok=True)
                raise
            finally:
                resp.close()

        _raise_if_cancelled(cancel_event)
        set_status(f"Unpacking Java {major}...")
        final_dir = runtimes_root / str(major)
        part_dir = runtimes_root / f"{major}.part"
        shutil.rmtree(part_dir, ignore_errors=True)
        try:
            jre_home = _extract_jre_archive(archive_path, part_dir)
            for exe in _java_exe_candidates(jre_home / "bin"):
                if exe.is_file():
                    try:
                        os.chmod(exe, os.stat(exe).st_mode | stat.S_IXUSR | stat.S_IXGRP)
                    except OSError:
                        pass
            probe_exe = next((p for p in _java_exe_candidates(jre_home / "bin") if p.is_file()), None)
            if probe_exe is None or _parse_major(_probe_version(str(probe_exe)) or "") != major:
                raise RuntimeError(f"Downloaded Java {major} failed verification.")
            if final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            os.replace(jre_home, final_dir)
        finally:
            shutil.rmtree(part_dir, ignore_errors=True)

        archive_path.unlink(missing_ok=True)
        installed = managed_adoptium_executable(major)
        if not installed:
            raise RuntimeError(f"Java {major} did not install correctly.")
        set_status(f"Java {major} ready")
        return installed
    finally:
        lock.release()
