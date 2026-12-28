"""GitHub release discovery and the compiled updater handoff.

This module deliberately has no UI or account-storage dependencies. Source and
mock runs never download executables or modify an application installation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
import uuid
import zipfile

from wisc.core.paths import application_root, macos_bundle_root
from wisc.services import update_blocks


REPOSITORY = "wisc-team/wisc-launcher"
# Keep previously cached release links valid after the GitHub repository moves.
LEGACY_REPOSITORIES = ("wisc-launcher/wisc", "jaydeeppatil23/Gr8Launcher")
BUNDLE_NAMES = ("Wisc", "Gr8Launcher")
RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
CHECK_INTERVAL = 6 * 60 * 60
MAX_PACKAGE_SIZE = 1024 * 1024 * 1024
MAX_EXPANDED_SIZE = 3 * MAX_PACKAGE_SIZE
VERSION_RE = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)
HASH_RE = re.compile(r"[0-9a-fA-F]{64}")
# Trust the exact GitHub release bucket in the commercial AWS partition.
RELEASE_S3_HOST_RE = re.compile(
    r"github-production-release-asset-2e65be\.s3"
    r"(?:[.-][a-z]{2}-[a-z]+-[0-9]+|\.dualstack\.[a-z]{2}-[a-z]+-[0-9]+)?"
    r"\.amazonaws\.com"
)
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}


class UpdateError(RuntimeError):
    pass


class UpdateCancelled(UpdateError):
    pass


def normalize_version(value: str) -> str:
    if not isinstance(value, str):
        raise UpdateError("The launcher version is invalid.")
    match = VERSION_RE.fullmatch(value.strip())
    if not match or any(int(part) > 65535 for part in match.group(1, 2, 3)):
        raise UpdateError("The launcher version is invalid.")
    if match[4] and any(part.isdigit() and len(part) > 1 and part[0] == "0"
                        for part in match[4].split(".")):
        raise UpdateError("The prerelease version is invalid.")
    return value.strip().removeprefix("v")


def compare_versions(left: str, right: str) -> int:
    a, b = (VERSION_RE.fullmatch(normalize_version(value)) for value in (left, right))
    numbers_a, numbers_b = (tuple(int(v) for v in m.group(1, 2, 3)) for m in (a, b))
    if numbers_a != numbers_b:
        return 1 if numbers_a > numbers_b else -1
    if a[4] is None or b[4] is None:
        return (a[4] is None) - (b[4] is None)
    parts_a, parts_b = a[4].split("."), b[4].split(".")
    for x, y in zip(parts_a, parts_b):
        if x == y:
            continue
        if x.isdigit() and y.isdigit():
            return 1 if int(x) > int(y) else -1
        if x.isdigit() != y.isdigit():
            return -1 if x.isdigit() else 1
        return 1 if x > y else -1
    return (len(parts_a) > len(parts_b)) - (len(parts_a) < len(parts_b))


def read_version(root: Path | None = None) -> str:
    root = root or application_root()
    version_path = root / "VERSION"
    if root.name == "MacOS" and (bundle := macos_bundle_root(root)) is not None:
        resource_version = bundle / "Contents" / "Resources" / "VERSION"
        if resource_version.is_file():
            version_path = resource_version
    try:
        return normalize_version(version_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError):
        raise UpdateError("Could not read the launcher VERSION file.") from None


def version_label() -> str:
    try:
        return f"v{read_version()}"
    except UpdateError:
        return "Version unavailable"


def read_json(path: Path) -> dict:
    try:
        if path.stat().st_size > 16 * 1024 * 1024:
            return {}
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_relative(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise UpdateError("The update contains an unsafe file path.")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(
        part in (".", "..") or part.endswith((".", " "))
        or part.split(".", 1)[0].upper() in RESERVED_NAMES
        or any(ord(c) < 32 or c in '<>"|?*' for c in part)
        for part in path.parts
    ):
        raise UpdateError("The update contains an unsafe file path.")
    return value


def managed_path(root: Path, relative: str) -> Path:
    path = root / safe_relative(relative)
    if not path.resolve().is_relative_to(root.resolve()):
        raise UpdateError("An update path points outside its application folder.")
    cursor = path
    while cursor != root:
        if cursor.is_symlink() or (cursor.exists() and getattr(cursor.stat(), "st_file_attributes", 0) & 0x400):
            raise UpdateError("Update paths must not contain links or junctions.")
        cursor = cursor.parent
    return path


def _is_supported_os() -> bool:
    return os.name == "nt" or sys.platform.startswith("linux") or sys.platform == "darwin"


def _macos_arch_tag() -> str:
    machine = (platform.machine() or "").lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x64"


def updater_filename() -> str:
    return "updater.exe" if os.name == "nt" else "updater"


def executable_filename(bundle_name: str) -> str:
    return f"{bundle_name}.exe" if os.name == "nt" else bundle_name


def _subprocess_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def load_manifest(root: Path) -> dict:
    manifest = read_json(root / "bundle-manifest.json")
    if manifest.get("schema") != 1 or not isinstance(manifest.get("files"), dict):
        raise UpdateError("This copy has no supported bundle inventory. Install the latest release manually.")
    normalize_version(manifest.get("version", ""))
    names = set()
    for relative, entry in manifest["files"].items():
        safe_relative(relative)
        folded = relative.casefold()
        if folded in names or folded == "bundle-manifest.json" or not isinstance(entry, dict):
            raise UpdateError("The update bundle inventory is invalid.")
        names.add(folded)
        if (not isinstance(entry.get("size"), int) or isinstance(entry["size"], bool)
                or entry["size"] < 0 or not HASH_RE.fullmatch(str(entry.get("sha256", "")))):
            raise UpdateError("The update bundle inventory is invalid.")
    if not {"VERSION", updater_filename()} <= manifest["files"].keys():
        raise UpdateError("The update bundle is missing required application files.")
    manifest_executable(manifest)
    return manifest


def manifest_executable(manifest: dict) -> str:
    """Accept one known entry point, including inventories from older installs."""
    matches = [
        executable_filename(name)
        for name in BUNDLE_NAMES
        if executable_filename(name) in manifest["files"]
    ]
    if len(matches) != 1:
        raise UpdateError("The update bundle has no unique launcher executable.")
    return matches[0]


def verify_manifest(root: Path, manifest: dict) -> None:
    for relative, entry in manifest["files"].items():
        path = managed_path(root, relative)
        if not path.is_file() or path.stat().st_size != entry["size"] or file_hash(path) != entry["sha256"].lower():
            raise UpdateError(f"The application file {relative} is missing or modified. Use manual installation.")


def generate_manifest(root: Path, version: str) -> None:
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.name == "bundle-manifest.json":
            continue
        relative = path.relative_to(root).as_posix()
        managed_path(root, relative)
        files[relative] = {"size": path.stat().st_size, "sha256": file_hash(path)}
    atomic_json(root / "bundle-manifest.json", {"schema": 1, "version": normalize_version(version), "files": files})


def _extract_zip_bundle(package: Path, destination: Path, cancel: threading.Event) -> str:
    with zipfile.ZipFile(package) as archive:
        entries = archive.infolist()
        if len(entries) > 30000 or sum(entry.file_size for entry in entries) > MAX_EXPANDED_SIZE:
            raise UpdateError("The update archive is too large.")
        names = set()
        files = set()
        directories = set()
        bundle_name = None
        for entry in entries:
            name = entry.filename.rstrip("/")
            safe_relative(name)
            top = PurePosixPath(name).parts[0]
            if top not in BUNDLE_NAMES or (bundle_name is not None and top != bundle_name):
                raise UpdateError("The ZIP is not a single Wisc application bundle.")
            bundle_name = top
            key = name.casefold()
            if key in names or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise UpdateError("The update archive contains duplicate files or links.")
            names.add(key)
            (directories if entry.is_dir() else files).add(key)
            if entry.file_size > 1024 * 1024 and entry.file_size > max(1, entry.compress_size) * 1000:
                raise UpdateError("The update archive expands beyond the allowed limit.")
        for name in files:
            if name in directories or any(parent.as_posix().casefold() in files for parent in PurePosixPath(name).parents):
                raise UpdateError("The update archive has conflicting file paths.")
        if bundle_name is None:
            raise UpdateError("The update archive is empty.")
        needed = sum(entry.file_size for entry in entries)
        if shutil.disk_usage(destination.parent).free < needed + 32 * 1024 * 1024:
            raise UpdateError("There is not enough space to stage the update.")
        destination.mkdir()
        for entry in entries:
            if cancel.is_set():
                raise UpdateCancelled("Update download cancelled.")
            path = managed_path(destination, entry.filename.rstrip("/"))
            if entry.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
    return bundle_name


def _extract_tar_bundle(package: Path, destination: Path, cancel: threading.Event) -> str:
    with tarfile.open(package, "r:gz") as archive:
        entries = archive.getmembers()
        if len(entries) > 30000 or sum(max(0, entry.size) for entry in entries) > MAX_EXPANDED_SIZE:
            raise UpdateError("The update archive is too large.")
        names = set()
        files = set()
        directories = set()
        bundle_name = None
        for entry in entries:
            name = entry.name.lstrip("./").rstrip("/")
            if not name:
                continue
            safe_relative(name)
            if not (entry.isdir() or entry.isfile()):
                raise UpdateError("The update archive contains unsupported links or special files.")
            top = PurePosixPath(name).parts[0]
            if top not in BUNDLE_NAMES or (bundle_name is not None and top != bundle_name):
                raise UpdateError("The archive is not a single Wisc application bundle.")
            bundle_name = top
            key = name.casefold()
            if key in names:
                raise UpdateError("The update archive contains duplicate files or links.")
            names.add(key)
            (directories if entry.isdir() else files).add(key)
        for name in files:
            if name in directories or any(parent.as_posix().casefold() in files for parent in PurePosixPath(name).parents):
                raise UpdateError("The update archive has conflicting file paths.")
        if bundle_name is None:
            raise UpdateError("The update archive is empty.")
        needed = sum(max(0, entry.size) for entry in entries)
        if shutil.disk_usage(destination.parent).free < needed + 32 * 1024 * 1024:
            raise UpdateError("There is not enough space to stage the update.")
        destination.mkdir()
        for entry in entries:
            if cancel.is_set():
                raise UpdateCancelled("Update download cancelled.")
            name = entry.name.lstrip("./").rstrip("/")
            if not name:
                continue
            path = managed_path(destination, name)
            if entry.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(entry)
                if source is None:
                    raise UpdateError("The update archive contains an unreadable file.")
                with source, path.open("xb") as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
                if os.name != "nt":
                    os.chmod(path, 0o755 if (entry.mode & 0o111) else 0o644)
    return bundle_name


def verify_macos_app_bundle(bundle: Path, version: str) -> dict:
    """Verify signed app bundles and read inventories from older macOS packages."""
    macos_dir = bundle / "Contents" / "MacOS"
    expected_version = normalize_version(version)
    if read_version(macos_dir) != expected_version:
        raise UpdateError("The downloaded bundle does not match the selected release.")
    if not (bundle / "Contents" / "Resources" / "VERSION").is_file():
        manifest = load_manifest(macos_dir)
        if manifest["version"] != expected_version:
            raise UpdateError("The downloaded bundle does not match the selected release.")
        verify_manifest(macos_dir, manifest)
        return manifest

    for name in ("Wisc", "updater"):
        if not managed_path(macos_dir, name).is_file():
            raise UpdateError(f"The macOS bundle is missing {name}.")
    try:
        result = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--all-architectures", "--deep", "--strict", str(bundle)],
            capture_output=True, text=True, errors="replace", timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UpdateError(f"Could not verify the macOS bundle signature: {error}") from error
    if result.returncode:
        raise UpdateError(f"The macOS bundle signature is invalid.\n{result.stderr.strip()}")
    return {"version": expected_version}


def extract_macos_app_bundle(package: Path, destination: Path, version: str, cancel: threading.Event) -> dict:
    """Extract and verify a macOS ``Wisc.app`` tar.gz bundle, preserving internal symlinks."""
    if destination.exists():
        raise UpdateError("Update staging already exists.")
    expected_version = normalize_version(version)
    with tarfile.open(package, "r:gz") as archive:
        entries = archive.getmembers()
        if len(entries) > 30000 or sum(max(0, entry.size) for entry in entries) > MAX_EXPANDED_SIZE:
            raise UpdateError("The update archive is too large.")
        app_root_name = None
        for entry in entries:
            name = entry.name.lstrip("./").rstrip("/")
            if not name:
                continue
            safe_relative(name)
            if not (entry.isdir() or entry.isfile() or entry.issym()):
                raise UpdateError("The update archive contains unsupported special files.")
            top = PurePosixPath(name).parts[0]
            if top not in ("Wisc.app", "Gr8Launcher.app") or (app_root_name is not None and top != app_root_name):
                raise UpdateError("The archive is not a single Wisc.app bundle.")
            app_root_name = top
        if app_root_name is None:
            raise UpdateError("The update archive is empty.")
        needed = sum(max(0, entry.size) for entry in entries)
        if shutil.disk_usage(destination.parent).free < needed + 32 * 1024 * 1024:
            raise UpdateError("There is not enough space to stage the update.")
        destination.mkdir()
        app_root = (destination / app_root_name).resolve()
        for entry in entries:
            if cancel.is_set():
                raise UpdateCancelled("Update download cancelled.")
            name = entry.name.lstrip("./").rstrip("/")
            if not name:
                continue
            target = (destination / name)
            if not target.parent.resolve().is_relative_to(destination.resolve()):
                raise UpdateError("An update path points outside its staging folder.")
            if entry.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif entry.issym():
                link_dest = (target.parent / entry.linkname).resolve()
                if not link_dest.is_relative_to(app_root):
                    raise UpdateError("The update archive contains an unsafe symlink.")
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(entry.linkname, target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(entry)
                if source is None:
                    raise UpdateError("The update archive contains an unreadable file.")
                with source, target.open("xb") as out:
                    shutil.copyfileobj(source, out, 1024 * 1024)
                os.chmod(target, 0o755 if (entry.mode & 0o111) else 0o644)
    return verify_macos_app_bundle(app_root, expected_version)


def extract_bundle(package: Path, destination: Path, version: str, cancel: threading.Event) -> dict:
    if destination.exists():
        raise UpdateError("Update staging already exists.")
    if package.name.lower().endswith((".tar.gz", ".tgz")):
        bundle_name = _extract_tar_bundle(package, destination, cancel)
    else:
        bundle_name = _extract_zip_bundle(package, destination, cancel)
    root = destination / bundle_name
    manifest = load_manifest(root)
    if manifest_executable(manifest) != executable_filename(bundle_name):
        raise UpdateError("The bundle folder does not match its launcher executable.")
    if manifest["version"] != normalize_version(version) or read_version(root) != normalize_version(version):
        raise UpdateError("The downloaded bundle does not match the selected release.")
    verify_manifest(root, manifest)
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    if actual != set(manifest["files"]) | {"bundle-manifest.json"}:
        raise UpdateError("The update contains files missing from its inventory.")
    return manifest


def trusted_url(value: str, *, api: bool = False) -> str:
    if not isinstance(value, str):
        raise UpdateError("The release download address is invalid.")
    try:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        raise UpdateError("The release download address is invalid.") from None
    if api:
        valid_host = hostname == "api.github.com"
    else:
        valid_host = (
            hostname == "github.com"
            or hostname == "githubusercontent.com"
            or hostname.endswith(".githubusercontent.com")
            or RELEASE_S3_HOST_RE.fullmatch(hostname) is not None
        )
    if (parsed.scheme != "https" or not valid_host or parsed.username
            or parsed.password or port not in (None, 443)):
        raise UpdateError("The release contains an unsupported download address.")
    if hostname == "github.com" and not any(
        parsed.path == f"/{repository}/releases"
        or parsed.path.startswith(f"/{repository}/releases/")
        for repository in (REPOSITORY, *LEGACY_REPOSITORIES)
    ):
        raise UpdateError("The download is outside the launcher repository.")
    return value


@lru_cache(maxsize=1)
def _update_tls_context() -> ssl.SSLContext:
    """Use bundled public roots alongside local roots, including on asset redirects."""
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    context.load_default_certs()
    return context


class _ReleaseRedirect(HTTPRedirectHandler):
    def __init__(self, *, api: bool):
        self.api = api
        super().__init__()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        trusted_url(newurl, api=self.api)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def timestamp(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else 0.0


@dataclass(frozen=True)
class Release:
    version: str
    release_id: int
    page_url: str
    notes: str
    package_name: str
    package_id: int
    package_url: str
    package_size: int
    checksum_id: int
    checksum_url: str
    blockmap_name: str = ""
    blockmap_id: int = 0
    blockmap_url: str = ""
    blockmap_size: int = 0


def parse_release(document: dict, mode: str) -> Release:
    if document.get("draft") or document.get("prerelease"):
        raise UpdateError("The release is not a stable update.")
    version = normalize_version(document.get("tag_name", ""))
    if "-" in version:
        raise UpdateError("The release is not stable.")
    assets = document.get("assets", [])
    if not isinstance(assets, list):
        raise UpdateError("The release assets are invalid.")
    if os.name == "nt" and mode != "macos_app":
        filenames = [f"{name}-{version}-windows-x64" + ("-setup.exe" if mode == "installed" else ".zip")
                     for name in BUNDLE_NAMES]
    elif sys.platform == "darwin" or mode == "macos_app":
        arch = _macos_arch_tag()
        filenames = [f"{name}-{version}-macos-{arch}.tar.gz" for name in BUNDLE_NAMES]
    elif mode == "appimage":
        filenames = [f"{name}-{version}-linux-x86_64.AppImage" for name in BUNDLE_NAMES]
    elif mode == "deb":
        filenames = [f"{name}-{version}-linux-amd64.deb" for name in BUNDLE_NAMES]
    else:
        filenames = [f"{name}-{version}-linux-x64.tar.gz" for name in BUNDLE_NAMES]
    # Prefer the Wisc asset; older cached releases retain their exact filenames.
    filename = next((name for name in filenames if any(
        isinstance(item, dict) and item.get("name") == name for item in assets
    )), filenames[0])
    def asset(name: str) -> dict:
        matches = [item for item in assets if isinstance(item, dict) and item.get("name") == name]
        if len(matches) != 1 or matches[0].get("state", "uploaded") != "uploaded":
            raise UpdateError("The latest release is still being published. Try again later.")
        item = matches[0]
        if not isinstance(item.get("id"), int) or not isinstance(item.get("size"), int) or not 0 < item["size"] <= MAX_PACKAGE_SIZE:
            raise UpdateError("The release asset is invalid.")
        trusted_url(item.get("browser_download_url", ""))
        return item
    package, checksums = asset(filename), asset("SHA256SUMS.txt")
    if not isinstance(document.get("id"), int):
        raise UpdateError("The release identity is invalid.")
    blockmap_kwargs = {}
    bm_name = f"{filename}.blockmap.json"
    bm_matches = [item for item in assets if isinstance(item, dict) and item.get("name") == bm_name]
    if len(bm_matches) == 1 and bm_matches[0].get("state", "uploaded") == "uploaded":
        bm = bm_matches[0]
        if (isinstance(bm.get("id"), int) and isinstance(bm.get("size"), int)
                and 0 < bm["size"] <= update_blocks.MAX_MAP):
            try:
                trusted_url(bm.get("browser_download_url", ""))
                blockmap_kwargs = {
                    "blockmap_name": bm_name,
                    "blockmap_id": bm["id"],
                    "blockmap_url": bm["browser_download_url"],
                    "blockmap_size": bm["size"],
                }
            except UpdateError:
                pass
    return Release(version, document["id"], trusted_url(document.get("html_url", "")),
                   clean_release_notes(str(document.get("body") or ""))[:100000], filename, package["id"],
                   package["browser_download_url"], package["size"], checksums["id"], checksums["browser_download_url"],
                   **blockmap_kwargs)


def clean_release_notes(text: str) -> str:
    """Preserve Markdown formatting while hiding generated release metadata."""
    for prefix in ("wisc", "gr8-launcher"):
        text = re.sub(rf"<!-- {prefix}-preview:start -->.*?<!-- {prefix}-preview:end -->", "", text, flags=re.DOTALL)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def checksum_for(text: str, filename: str) -> str:
    matches = []
    for line in text.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[1].lstrip("*") == filename:
            if not HASH_RE.fullmatch(parts[0]):
                raise UpdateError("The package checksum is invalid.")
            matches.append(parts[0].lower())
    if len(matches) != 1:
        raise UpdateError("The release has no unique checksum for this package.")
    return matches[0]


def current_appimage() -> Path | None:
    if not sys.platform.startswith("linux") or not getattr(sys, "frozen", False):
        return None
    raw = os.environ.get("APPIMAGE", "")
    if not raw:
        return None
    candidate = Path(raw)
    return candidate.resolve() if candidate.is_file() else None


def installation_mode(root: Path) -> tuple[str, str]:
    if sys.platform == "darwin":
        if not getattr(sys, "frozen", False):
            return "source", ""
        bundle = macos_bundle_root(root)
        if bundle is None:
            if os.access(root, os.W_OK) and os.access(root.parent, os.W_OK):
                return "portable", ""
            return "readonly", ""
        if "/AppTranslocation/" in str(bundle):
            return "readonly", ""
        if os.access(bundle, os.W_OK) and os.access(bundle.parent, os.W_OK):
            return "macos_app", ""
        return "readonly", ""
    if os.name != "nt":
        if not sys.platform.startswith("linux") or not getattr(sys, "frozen", False):
            return "source", ""
        appimage = current_appimage()
        if appimage is not None:
            if os.access(appimage, os.W_OK) and os.access(appimage.parent, os.W_OK):
                return "appimage", ""
            return "readonly", ""
        if os.access(root, os.W_OK) and os.access(root.parent, os.W_OK):
            return "portable", ""
        if str(root) == "/opt/wisc" and shutil.which("dpkg") and shutil.which("pkexec"):
            return "deb", "allusers"
        return "readonly", ""
    import winreg
    subkey = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{449A7BDC-D374-4AAB-8D31-D699214AC088}_is1"
    matches = []
    for hive, scope in ((winreg.HKEY_CURRENT_USER, "currentuser"), (winreg.HKEY_LOCAL_MACHINE, "allusers")):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view) as key:
                    try:
                        location = winreg.QueryValueEx(key, "InstallLocation")[0]
                    except OSError:
                        return "unknown", ""
                if not isinstance(location, str) or not location.strip():
                    return "unknown", ""
                if os.path.normcase(str(Path(location).resolve())) == os.path.normcase(str(root.resolve())):
                    matches.append(scope)
            except FileNotFoundError:
                pass
            except OSError:
                return "unknown", ""
    if len(set(matches)) > 1:
        return "unknown", ""
    return ("installed", matches[0]) if matches else ("portable", "")


def process_identity(pid: int | None = None) -> dict:
    pid = pid or os.getpid()
    if sys.platform == "darwin":
        try:
            env = dict(os.environ)
            env["LC_ALL"] = "C"
            result = subprocess.run(
                ["ps", "-p", str(pid), "-o", "lstart="],
                capture_output=True,
                text=True,
                env=env,
                timeout=5,
            )
            started = result.stdout.strip()
            if result.returncode != 0 or not started:
                raise UpdateError("Could not identify the launcher process.")
            return {"pid": pid, "started": started}
        except (OSError, subprocess.SubprocessError):
            raise UpdateError("Could not identify the launcher process.") from None
    if os.name != "nt":
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat.rfind(")")
            if rparen == -1:
                raise UpdateError("Could not identify the launcher process.")
            fields = stat[rparen + 2:].split()
            if len(fields) < 20:
                raise UpdateError("Could not identify the launcher process.")
            return {"pid": pid, "started": fields[19]}
        except OSError:
            raise UpdateError("Could not identify the launcher process.") from None
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise UpdateError("Could not identify the launcher process.")
    try:
        values = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)):
            raise UpdateError("Could not identify the launcher process.")
        started = values[0].dwHighDateTime << 32 | values[0].dwLowDateTime
        return {"pid": pid, "started": str(started)}
    finally:
        kernel.CloseHandle(handle)


def process_alive(identity: dict) -> bool:
    try:
        return process_identity(int(identity["pid"])) == identity
    except (UpdateError, OSError, KeyError, ValueError, TypeError):
        return False


def update_environment(name: str) -> str:
    """Current names take precedence over overrides from older installations."""
    return os.environ.get(f"WISC_UPDATE_{name}", os.environ.get(f"GR8_UPDATE_{name}", ""))


def pop_update_environment(name: str) -> str:
    current = os.environ.pop(f"WISC_UPDATE_{name}", None)
    legacy = os.environ.pop(f"GR8_UPDATE_{name}", "")
    return current if current is not None else legacy


def default_update_cache() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        current, legacy = (base / name / "updates" for name in BUNDLE_NAMES)
        return legacy if not current.is_dir() and legacy.is_dir() else current
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "Wisc" / "updates"
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "wisc" / "updates"


class UpdateService:
    def __init__(self, *, root: Path | None = None, cache: Path | None = None):
        self.root = (root or application_root()).resolve()
        self.mock = update_environment("MOCK") == "1"
        supported_os = _is_supported_os()
        self.packaged = bool(getattr(sys, "frozen", False)) and supported_os and not self.mock
        self.appimage = current_appimage() if self.packaged else None
        self.macos_app = macos_bundle_root(self.root) if (self.packaged and sys.platform == "darwin") else None
        self.target = self.appimage if self.appimage is not None else (self.macos_app if self.macos_app is not None else self.root)
        self.mode, self.scope = installation_mode(self.root) if self.packaged else ("source", "")
        base = cache or default_update_cache()
        self.cache = base / "mock" if self.mock else base
        self.installation_id = hashlib.sha256(os.path.normcase(str(self.target)).encode()).hexdigest()
        self.state_path = self.cache / "installations" / self.installation_id / "state.json"
        self.discovery_path = self.cache / "discovery.json"
        self.cancel = threading.Event()
        self.prepared: Path | None = None
        self.prepared_release: Release | None = None
        self._lock = threading.Lock()
        saved = read_json(self.state_path).get("prepared")
        if self.packaged and isinstance(saved, str):
            candidate = Path(saved)
            if candidate.resolve().parent.parent == (self.cache / "operations").resolve():
                handoff = read_json(candidate)
                try:
                    release = Release(**handoff.get("release", {}))
                    trusted_url(release.page_url)
                    if (handoff.get("app_dir") == str(self.target) and handoff.get("old_version") == read_version(self.root)
                            and compare_versions(release.version, read_version(self.root)) > 0
                            and not read_json(candidate.parent / "result.json")
                            and Path(handoff.get("package", "")).is_file()):
                        self.prepared, self.prepared_release = candidate, release
                except (UpdateError, TypeError, ValueError, OSError):
                    pass

    def can_apply(self) -> bool:
        return self.packaged and self.mode in ("installed", "portable", "appimage", "deb", "macos_app") and (self.root / updater_filename()).is_file()

    def _response(self, url: str, *, etag: str = "", api: bool = False, extra_headers: dict[str, str] | None = None):
        trusted_url(url, api=api)
        headers = {"User-Agent": f"Wisc-Updater/{version_label()}", "Accept": "application/vnd.github+json" if api else "application/octet-stream"}
        if etag:
            headers["If-None-Match"] = etag
        if extra_headers:
            headers.update(extra_headers)
        opener = build_opener(_ReleaseRedirect(api=api), HTTPSHandler(context=_update_tls_context()))
        try:
            response = opener.open(Request(url, headers=headers), timeout=10)
        except URLError as error:
            if isinstance(error.reason, ssl.SSLCertVerificationError):
                raise UpdateError(
                    "Could not verify GitHub’s certificate. Check your system clock and network, then retry."
                ) from None
            raise
        trusted_url(response.geturl(), api=api)
        return response

    def check(self, *, manual: bool = False, fresh: bool = False) -> Release | None:
        current = read_version(self.root)
        if self.mock:
            major, minor, patch = current.split("-", 1)[0].split(".")
            version = f"{major}.{minor}.{int(patch) + 1}"
            return Release(version, 1, f"https://github.com/{REPOSITORY}/releases", "Preview of the launcher update flow. No application files will be changed.", "preview.zip", 1, "", 100, 2, "")
        cache = read_json(self.discovery_path)
        now = time.time()
        if now < timestamp(cache.get("backoff_until")):
            raise UpdateError("GitHub is limiting update checks. Try again later.")
        document = cache.get("release")
        if manual or fresh or now - timestamp(cache.get("last_success")) >= CHECK_INTERVAL or not isinstance(document, dict):
            try:
                with self._response(RELEASE_URL, etag=str(cache.get("etag", "")), api=True) as response:
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024:
                        raise UpdateError("The update response is too large.")
                    document = json.loads(raw)
                    if not isinstance(document, dict):
                        raise UpdateError("The update response is invalid.")
                    parse_release(document, self.mode)
                    cache = {"release": document, "etag": response.headers.get("ETag", ""), "last_success": now}
            except HTTPError as error:
                if error.code == 304 and isinstance(document, dict):
                    parse_release(document, self.mode)
                    cache["last_success"] = now
                elif error.code == 304:
                    cache.pop("etag", None)
                    atomic_json(self.discovery_path, cache)
                    return self.check(manual=True)
                elif error.code in (403, 429):
                    try:
                        backoff = max(now + float(error.headers.get("Retry-After", "300")), float(error.headers.get("X-RateLimit-Reset", "0")))
                    except ValueError:
                        backoff = now + 300
                    cache["backoff_until"] = backoff
                    atomic_json(self.discovery_path, cache)
                    raise UpdateError("GitHub is limiting update checks. Try again later.") from None
                else:
                    raise UpdateError("Could not check for launcher updates. Check your connection and try again.") from None
            except (OSError, ValueError):
                raise UpdateError("Could not check for launcher updates. Check your connection and try again.") from None
            atomic_json(self.discovery_path, cache)
        release = parse_release(document, self.mode)
        return release if compare_versions(release.version, current) > 0 else None

    def should_notify(self, version: str) -> bool:
        state = read_json(self.state_path)
        return state.get("snoozed_version") != version or time.time() >= timestamp(state.get("snoozed_until"))

    def _verify_release_identity(self, release: Release) -> None:
        with self._response(f"https://api.github.com/repos/{REPOSITORY}/releases/{release.release_id}", api=True) as response:
            content = response.read(2 * 1024 * 1024 + 1)
        if len(content) > 2 * 1024 * 1024:
            raise UpdateError("The release response is too large.")
        document = json.loads(content)
        if not isinstance(document, dict):
            raise UpdateError("The release response is invalid.")
        current = parse_release(document, self.mode)
        if (current.release_id, current.version, current.package_id, current.package_size, current.checksum_id,
                current.blockmap_id) != (
                release.release_id, release.version, release.package_id, release.package_size, release.checksum_id,
                release.blockmap_id):
            raise UpdateError("The release changed while downloading. Check for updates and try again.")

    def snooze(self, version: str) -> None:
        state = read_json(self.state_path)
        state.update(snoozed_version=version, snoozed_until=time.time() + 24 * 60 * 60)
        atomic_json(self.state_path, state)

    def _baseline_path(self) -> Path:
        return self.cache / "installations" / self.installation_id / f"baseline-{self.mode}.pkg"

    def _baseline_candidates(self) -> list[Path]:
        if self.mode == "appimage" and self.appimage is not None:
            return [self.appimage]
        candidates = [self._baseline_path()]
        ops_dir = self.cache / "operations"
        if ops_dir.is_dir():
            for op in sorted(ops_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:4]:
                handoff = read_json(op / "handoff.json")
                pkg = handoff.get("package")
                if isinstance(pkg, str) and pkg and handoff.get("mode") == self.mode:
                    candidates.append(Path(pkg))
        return candidates

    def _save_baseline(self, package: Path) -> None:
        if self.mode == "appimage":
            return
        target = self._baseline_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            try:
                os.link(package, temp)
            except OSError:
                shutil.copy2(package, temp)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)

    def _download_blockmap(
        self,
        release: Release,
        sums_text: str,
        expected_package_hash: str,
        partial: Path,
        deadline: float,
        progress,
    ) -> bool:
        if not release.blockmap_url or not release.blockmap_name:
            return False
        baseline = next(
            (p for p in self._baseline_candidates()
             if p.is_file() and not p.is_symlink() and 1024 <= p.stat().st_size <= MAX_PACKAGE_SIZE),
            None,
        )
        if baseline is None:
            return False
        expected_map_hash = checksum_for(sums_text, release.blockmap_name)
        with self._response(release.blockmap_url) as response:
            body = response.read(update_blocks.MAX_MAP + 1)
        if len(body) != release.blockmap_size or len(body) > update_blocks.MAX_MAP:
            return False
        if hashlib.sha256(body).hexdigest() != expected_map_hash:
            raise UpdateError("The block map failed its integrity check. Download it again.")
        blocks = update_blocks.parse(body, release.package_size, expected_package_hash)

        def check_cancel():
            if self.cancel.is_set():
                raise UpdateCancelled("Update download cancelled.")
            if time.monotonic() > deadline:
                raise UpdateError("The download took too long. Try again.")

        path_info = baseline.lstat()
        with baseline.open("rb") as source:
            fd_info = os.fstat(source.fileno())
            if (path_info.st_size, path_info.st_mtime_ns) != (fd_info.st_size, fd_info.st_mtime_ns):
                return False
            local = update_blocks.index(source, check=check_cancel)
            if (update_blocks.file_identity(fd_info) != update_blocks.file_identity(os.fstat(source.fileno()))
                    or update_blocks.file_identity(path_info) != update_blocks.file_identity(baseline.lstat())):
                return False
            missing = update_blocks.ranges(blocks, local)
            needed = sum(end - start + 1 for start, end in missing)
            if len(missing) > 64 or needed + release.blockmap_size >= release.package_size * 0.9:
                return False
            with partial.open("xb") as output:
                output.truncate(release.package_size)
                for block in blocks:
                    check_cancel()
                    offset = local.get((block.size, block.sha256))
                    if offset is None:
                        continue
                    source.seek(offset)
                    data = source.read(block.size)
                    if len(data) != block.size or hashlib.sha256(data).hexdigest() != block.sha256:
                        return False
                    output.seek(block.offset)
                    output.write(data)
                received = 0
                total_needed = max(1, needed)
                if not missing:
                    progress(1, 1)
                for start, end in missing:
                    check_cancel()
                    length = end - start + 1
                    with self._response(
                        release.package_url,
                        extra_headers={"Range": f"bytes={start}-{end}"},
                    ) as response:
                        if (getattr(response, "status", None) != 206
                                or response.headers.get("Content-Range") != f"bytes {start}-{end}/{release.package_size}"):
                            return False
                        output.seek(start)
                        count = 0
                        while count < length:
                            check_cancel()
                            chunk = response.read(min(128 * 1024, length - count))
                            if not chunk:
                                break
                            output.write(chunk)
                            count += len(chunk)
                            received += len(chunk)
                            progress(min(received, total_needed), total_needed)
                        if count != length:
                            return False
                output.flush()
                os.fsync(output.fileno())
        if partial.stat().st_size != release.package_size or file_hash(partial) != expected_package_hash:
            return False
        return True

    def download(self, release: Release, progress) -> Path | None:
        if self.mock:
            self.cancel.clear()
            for completed in range(0, 101, 5):
                if self.cancel.wait(0.04):
                    raise UpdateCancelled("Update preview cancelled.")
                progress(completed, 100)
            return None
        if not self.can_apply():
            raise UpdateError("Automatic installation is available only in writable packaged builds.")
        if not self._lock.acquire(blocking=False):
            raise UpdateError("An update download is already in progress.")
        operation = self.cache / "operations" / uuid.uuid4().hex
        staging = None
        try:
            if self.pending_live():
                raise UpdateError("Another update is already being applied.")
            self.cancel.clear()
            operation.mkdir(parents=True)
            self._verify_release_identity(release)
            with self._response(release.checksum_url) as response:
                content = response.read(1024 * 1024 + 1)
                if len(content) > 1024 * 1024:
                    raise UpdateError("The checksum file is too large.")
            expected = checksum_for(content.decode("utf-8-sig"), release.package_name)
            if shutil.disk_usage(operation).free < release.package_size + 32 * 1024 * 1024:
                raise UpdateError("There is not enough space to download the update.")
            partial = operation / "package.part"
            deadline = time.monotonic() + 30 * 60
            used_blockmap = False
            if release.blockmap_url:
                try:
                    used_blockmap = self._download_blockmap(
                        release, content.decode("utf-8-sig"), expected, partial, deadline, progress,
                    )
                except (UpdateCancelled, UpdateError):
                    raise
                except (OSError, ValueError):
                    used_blockmap = False
                if not used_blockmap:
                    partial.unlink(missing_ok=True)
            if not used_blockmap:
                completed = 0
                with self._response(release.package_url) as response, partial.open("xb") as stream:
                    while True:
                        if self.cancel.is_set():
                            raise UpdateCancelled("Update download cancelled.")
                        if time.monotonic() > deadline:
                            raise UpdateError("The download took too long. Try again.")
                        block = response.read(128 * 1024)
                        if not block:
                            break
                        completed += len(block)
                        if completed > release.package_size:
                            raise UpdateError("The downloaded package size is invalid.")
                        stream.write(block)
                        progress(completed, release.package_size)
                if completed != release.package_size or file_hash(partial) != expected:
                    raise UpdateError("The update failed its integrity check. Download it again.")
            self._verify_release_identity(release)
            package = operation / release.package_name
            partial.rename(package)
            self._save_baseline(package)
            old_version = read_version(self.root)
            if self.mode == "macos_app":
                verify_macos_app_bundle(self.target, old_version)
            else:
                old_manifest = load_manifest(self.root)
                if old_manifest["version"] != old_version:
                    raise UpdateError("The installed bundle inventory does not match VERSION.")
                verify_manifest(self.root, old_manifest)
            bundle_root = ""
            if self.mode == "portable":
                staging = self.target.parent / f".wisc-update-{operation.name}"
                staging.mkdir()
                new_manifest = extract_bundle(package, staging / "payload", release.version, self.cancel)
                bundle_root = Path(manifest_executable(new_manifest)).stem
            elif self.mode == "macos_app":
                staging = self.target.parent / f".wisc-update-{operation.name}"
                staging.mkdir()
                extract_macos_app_bundle(package, staging / "payload", release.version, self.cancel)
                bundle_root = "Wisc.app"
            helper_name = updater_filename()
            shutil.copy2(self.root / helper_name, operation / helper_name)
            if os.name != "nt":
                os.chmod(operation / helper_name, 0o755)
            handoff = {"schema": 1, "operation_id": operation.name, "nonce": uuid.uuid4().hex,
                       "app_dir": str(self.target), "appimage": str(self.appimage or ""),
                       "mode": self.mode, "scope": self.scope,
                       "old_version": old_version, "new_version": release.version,
                       "package": str(package), "package_hash": expected,
                       "staging": str(staging) if staging else "", "bundle_root": bundle_root,
                       "state_path": str(self.state_path), "release": asdict(release)}
            atomic_json(operation / "handoff.json", handoff)
            if os.name == "nt":
                (operation / "Recover.cmd").write_text('@echo off\n"%~dp0updater.exe" --recover "%~dp0handoff.json"\n', encoding="utf-8")
            else:
                recover = operation / "recover.sh"
                recover.write_text('#!/usr/bin/env sh\nDIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\nexec "$DIR/updater" --recover "$DIR/handoff.json"\n', encoding="utf-8")
                os.chmod(recover, 0o755)
            self.prepared = operation / "handoff.json"
            self.prepared_release = release
            state = read_json(self.state_path)
            state["prepared"] = str(self.prepared)
            atomic_json(self.state_path, state)
            return self.prepared
        except Exception:
            # Only remove this attempt's generated trees, after containment checks.
            if staging and staging.resolve() == self.target.parent / f".wisc-update-{operation.name}":
                shutil.rmtree(staging, ignore_errors=True)
            if operation.resolve().parent == (self.cache / "operations").resolve():
                shutil.rmtree(operation, ignore_errors=True)
            raise
        finally:
            self._lock.release()

    def pending_live(self) -> bool:
        state = read_json(self.state_path)
        operation = state.get("pending")
        if not operation:
            return False
        handoff = Path(operation)
        if handoff.resolve().parent.parent != (self.cache / "operations").resolve():
            raise UpdateError("The pending update state is invalid.")
        result = read_json(handoff.parent / "result.json")
        if result:
            return False
        helper = read_json(handoff.parent / "ready.json").get("process", {})
        return process_alive(helper) if helper else True

    def start_helper(self) -> subprocess.Popen:
        if not self.can_apply() or not self.prepared:
            raise UpdateError("No verified update is ready to apply.")
        if self.pending_live():
            raise UpdateError("Another update is already being applied.")
        handoff = read_json(self.prepared)
        if handoff.get("app_dir") != str(self.target):
            raise UpdateError("The update target is invalid.")
        handoff["launcher"] = process_identity()
        atomic_json(self.prepared, handoff)
        state = read_json(self.state_path)
        state["pending"] = str(self.prepared)
        atomic_json(self.state_path, state)
        try:
            return subprocess.Popen([str(self.prepared.parent / updater_filename()), "--apply", str(self.prepared)],
                                    cwd=self.prepared.parent, **_subprocess_kwargs())
        except OSError:
            state.pop("pending", None)
            atomic_json(self.state_path, state)
            raise UpdateError("Could not start the updater. Use the release page to update manually.") from None

    def result(self) -> dict:
        pending = read_json(self.state_path).get("pending")
        if not pending:
            return {}
        path = Path(pending)
        if path.resolve().parent.parent != (self.cache / "operations").resolve():
            return {}
        return read_json(path.parent / "result.json")


def startup_guard() -> None:
    """Run before importing persistence or initializing the normal UI."""
    if not getattr(sys, "frozen", False) or not _is_supported_os() or update_environment("MOCK") == "1":
        return
    service = UpdateService()
    state = read_json(service.state_path)
    pending = state.get("pending")
    if not pending:
        return
    handoff_path = Path(pending)
    if handoff_path.resolve().parent.parent != (service.cache / "operations").resolve():
        raise UpdateError("The pending update state is invalid.")
    handoff = read_json(handoff_path)
    if handoff.get("app_dir") != str(service.target):
        raise UpdateError("The pending update target is invalid.")
    session = update_environment("HANDOFF")
    if session == pending and update_environment("NONCE") == handoff.get("nonce"):
        return
    result = read_json(handoff_path.parent / "result.json")
    if result.get("status") in ("succeeded", "rolled_back", "recovered", "failed"):
        return
    ready = read_json(handoff_path.parent / "ready.json")
    if process_alive(ready.get("process", {})):
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "An update is already in progress. Please wait for the launcher to reopen.", "Wisc", 0x40)
        else:
            print("An update is already in progress. Please wait for the launcher to reopen.", file=sys.stderr)
    else:
        subprocess.Popen([str(handoff_path.parent / updater_filename()), "--recover", str(handoff_path)], **_subprocess_kwargs())
    raise SystemExit(0)


def acknowledge_startup() -> None:
    path = pop_update_environment("HANDOFF")
    nonce = pop_update_environment("NONCE")
    if not path or not getattr(sys, "frozen", False) or not _is_supported_os() or update_environment("MOCK") == "1":
        return
    handoff_path = Path(path)
    handoff = read_json(handoff_path)
    mac_bundle = macos_bundle_root() if sys.platform == "darwin" else None
    target = str(current_appimage() or mac_bundle or application_root())
    if handoff.get("app_dir") != target or nonce != handoff.get("nonce"):
        raise UpdateError("The update startup acknowledgement is invalid.")
    atomic_json(handoff_path.parent / "ack.json", {"operation_id": handoff["operation_id"],
                "nonce": nonce, "version": read_version(), "process": process_identity()})
