"""Build a macOS (x64 or arm64) .app bundle, .tar.gz update archive, and .dmg installer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from tempfile import TemporaryDirectory


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "Wisc"
BUNDLE_IDENTIFIER = "com.wisc.launcher"
MIN_MACOS_VERSION = "12.0"
ARCH_SPECS = {
    "x64": ("x86_64", "x86_64", "amd64", "macos-x64"),
    "arm64": ("arm64", "arm64", "arm64", "macos-arm64"),
}
VERSION_PATTERN = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)


def parse_version(value: str) -> tuple[str, str]:
    """Validate and normalize a release version string and its numeric CFBundleVersion."""
    match = VERSION_PATTERN.fullmatch(value)
    if not match:
        raise ValueError("Use a version such as 1.0.0 or v1.0.0-beta.1.")
    if any(int(part) > 65535 for part in match.group(1, 2, 3)):
        raise ValueError("Version components must be at most 65535.")
    if match[4] and any(
        part.isdigit() and len(part) > 1 and part.startswith("0")
        for part in match[4].split(".")
    ):
        raise ValueError("Numeric prerelease identifiers cannot have leading zeros.")
    return value.removeprefix("v"), ".".join(match.group(1, 2, 3))


def read_project_version(path: Path | None = None) -> str:
    """Read the version selected for the next release, including UTF-8 BOM files."""
    path = path if path is not None else PROJECT_ROOT / "VERSION"
    return parse_version(path.read_text(encoding="utf-8-sig").strip())[0]


def check_build_directory(path: Path) -> None:
    if path.resolve() != path or not path.is_relative_to(PROJECT_ROOT):
        raise RuntimeError(f"Build directory must stay inside the workspace: {path}")


def create_icns(png_path: Path, work_dir: Path) -> Path:
    """Generate a macOS .icns icon set from a square PNG using sips and iconutil."""
    sips = shutil.which("sips")
    iconutil = shutil.which("iconutil")
    if not sips or not iconutil:
        raise RuntimeError("macOS sips and iconutil are required to generate Wisc.icns.")

    iconset = work_dir / "Wisc.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True, exist_ok=True)

    sizes = (
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    )
    for px, filename in sizes:
        subprocess.run(
            [sips, "-z", str(px), str(px), str(png_path), "--out", str(iconset / filename)],
            check=True,
            stdout=subprocess.DEVNULL,
        )

    icns_path = work_dir / "wisc.icns"
    icns_path.unlink(missing_ok=True)
    subprocess.run([iconutil, "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
    if not icns_path.is_file():
        raise RuntimeError("iconutil did not produce wisc.icns.")
    return icns_path


def patch_info_plist(plist_path: Path, version: str, numeric_version: str) -> None:
    """Populate bundle metadata and Retina display flags in Info.plist."""
    if not plist_path.is_file():
        raise RuntimeError(f"Missing Info.plist in app bundle: {plist_path}")
    with plist_path.open("rb") as stream:
        info = plistlib.load(stream)
    info["CFBundleName"] = APP_NAME
    info["CFBundleDisplayName"] = APP_NAME
    info["CFBundleIdentifier"] = BUNDLE_IDENTIFIER
    info["CFBundleShortVersionString"] = version
    info["CFBundleVersion"] = numeric_version
    info["LSMinimumSystemVersion"] = MIN_MACOS_VERSION
    info["LSBackgroundOnly"] = False
    info["NSHighResolutionCapable"] = True
    info["NSSupportsAutomaticGraphicsSwitching"] = True
    with plist_path.open("wb") as stream:
        plistlib.dump(info, stream)


def default_arch() -> str:
    machine = (platform.machine() or "").lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x64"


def verify_macos_runtime(app_bundle: Path, machine: str) -> None:
    """Reject newer deployment targets even if this runner can launch them."""
    from macholib import mach_o
    from macholib.MachO import MachO
    from macholib.SymbolTable import SymbolTable
    from macholib.util import iter_platform_files

    major, minor = map(int, MIN_MACOS_VERSION.split("."))
    limit = (major << 16) | (minor << 8)
    required = {"Wisc", "updater", "QtCore.abi3.so", "QtCore", "QtGui", "QtWidgets", "libqcocoa.dylib"}
    count = 0
    for path in iter_platform_files(str(app_bundle / "Contents")):
        binary = MachO(path, allow_unknown_load_commands=True)
        header = next((h for h in binary.headers
                       if mach_o.CPU_TYPE_NAMES.get(h.header.cputype, "").lower() == machine), None)
        name = Path(path).name
        if header is None:
            raise RuntimeError(f"{name} has no {machine} slice.")
        target = None
        for command, data, _ in header.commands:
            if command.cmd == mach_o.LC_BUILD_VERSION and data.platform == mach_o.PLATFORM_MACOS:
                target = data.minos
            elif command.cmd == mach_o.LC_VERSION_MIN_MACOSX:
                target = data.version
        if target is None:
            raise RuntimeError(f"{name} has no macOS deployment target.")
        if target > limit:
            version = f"{target >> 16}.{(target >> 8) & 255}.{target & 255}"
            raise RuntimeError(f"{name} needs macOS {version}, above the declared {MIN_MACOS_VERSION}.")
        if name == "QtCore.abi3.so":
            for symbol, imported in SymbolTable(binary, header).undefsyms:
                if b"__libcpp_verbose_abort" in imported and not symbol.n_desc & mach_o.N_WEAK_REF:
                    raise RuntimeError(f"{name} needs a newer libc++ than macOS {MIN_MACOS_VERSION} provides.")
        required.discard(name)
        count += 1
    if required:
        raise RuntimeError(f"Missing native app components: {', '.join(sorted(required))}")
    print(f"Verified {count} {machine} deployment targets for macOS {MIN_MACOS_VERSION}.", flush=True)


def adhoc_codesign(app_bundle: Path) -> None:
    """Sign the added updater and reseal the bundle after modifying its resources."""
    codesign = shutil.which("codesign")
    if not codesign:
        raise RuntimeError("macOS codesign tool is unavailable.")
    # PyInstaller already signs the embedded frameworks and libraries.
    updater = app_bundle / "Contents" / "MacOS" / "updater"
    subprocess.run([codesign, "--force", "--sign", "-", str(updater)], check=True)
    subprocess.run([codesign, "--force", "--sign", "-", str(app_bundle)], check=True)
    subprocess.run([codesign, "--verify", "--all-architectures", "--deep", "--strict", str(app_bundle)], check=True)


def smoke_test_bundle(app_bundle: Path, work_dir: Path) -> None:
    """Launch the package through LaunchServices and wait for the native Home window."""
    print(f"Launching {app_bundle} through macOS LaunchServices.", flush=True)
    with TemporaryDirectory(dir=work_dir, prefix="smoke-home-") as tmp:
        home = Path(tmp).resolve()
        data_dir = home / "Library" / "Application Support" / "minecraft" / "wisc"
        data_dir.mkdir(parents=True)
        (data_dir / "installations.json").write_text('{"installations": []}\n', encoding="utf-8")
        (data_dir / "settings.json").write_text(json.dumps({
            "check_updates_automatically": False,
            "discord_rpc": False,
            "onboarding_completed": True,
        }), encoding="utf-8")
        output, errors = home / "stdout.log", home / "stderr.log"
        output.touch()
        errors.touch()
        try:
            subprocess.run(
                ["/usr/bin/open", "-n", "-W", "-a", str(app_bundle),
                 "--env", f"HOME={home}", "--env", "QT_QPA_PLATFORM=cocoa",
                 "--stdout", str(output), "--stderr", str(errors), "--args", "--smoke-test"],
                cwd=work_dir, timeout=55, check=True,
            )
            if "Wisc window ready (cocoa)" not in output.read_text(encoding="utf-8", errors="replace").splitlines():
                raise RuntimeError("The installed app never showed its macOS Home window.")
        except subprocess.TimeoutExpired as error:
            # `open -W` waits for the app without owning its process. Match only this staged copy.
            launcher = app_bundle.resolve() / "Contents" / "MacOS" / APP_NAME
            subprocess.run(["/usr/bin/pkill", "-f", f"^{re.escape(str(launcher))} --smoke-test$"], check=False)
            raise RuntimeError("The installed app timed out while opening its macOS Home window.") from error
        finally:
            for log in (output, errors, data_dir / "launcher-errors.log"):
                if log.is_file() and log.stat().st_size:
                    print(log.read_text(encoding="utf-8", errors="replace").rstrip(), flush=True)


def create_tar_gz(app_bundle: Path, output_archive: Path) -> Path:
    """Archive Wisc.app preserving symlinks and POSIX permissions for auto-updates."""
    with tarfile.open(output_archive, "w:gz", dereference=False) as archive:
        archive.add(app_bundle, arcname=app_bundle.name, recursive=True)
    return output_archive


def estimate_dmg_size_mb(app_bundle: Path) -> int:
    """Estimate a generous sparse-image virtual size in MiB for the staged app bundle."""
    total_bytes = 0
    for root, dirs, files in os.walk(app_bundle, followlinks=False):
        root_path = Path(root)
        total_bytes += 4096 * (1 + len(dirs) + len(files))
        for name in files:
            try:
                stat_result = (root_path / name).lstat()
            except OSError:
                continue
            total_bytes += stat_result.st_size
    estimated_mb = int((total_bytes / (1024 * 1024)) * 1.35) + 32
    return max(64, estimated_mb)


def attach_dmg(hdiutil: str, image_path: Path, mount_dir: Path, *, read_only: bool = False) -> str:
    """Attach a disk image privately and return its device node or mountpoint."""
    result = subprocess.run(
        [
            hdiutil, "attach",
            "-readonly" if read_only else "-readwrite",
            "-noverify",
            "-noautoopen",
            "-nobrowse",
            "-plist",
            "-mountpoint", str(mount_dir),
            str(image_path),
        ],
        check=True,
        capture_output=True,
    )
    payload = plistlib.loads(result.stdout)
    fallback_dev = ""
    for entity in payload.get("system-entities", []):
        dev_entry = entity.get("dev-entry")
        if not isinstance(dev_entry, str) or not dev_entry:
            continue
        if entity.get("mount-point"):
            return dev_entry
        if not fallback_dev:
            fallback_dev = dev_entry
    return fallback_dev or str(mount_dir)


def detach_dmg(hdiutil: str, target: str, *, attempts: int = 5) -> None:
    """Detach a mounted DMG volume with backoff and -force fallback on busy volumes."""
    for attempt in range(1, attempts + 1):
        cmd = [hdiutil, "detach"]
        if attempt >= 3:
            cmd.append("-force")
        cmd.append(target)
        result = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        if result.returncode == 0:
            return
        if attempt == attempts:
            raise subprocess.CalledProcessError(result.returncode, cmd, stderr=result.stderr)
        time.sleep(min(attempt, 4))


def _suppress_volume_indexing(mount_dir: Path) -> None:
    """Prevent Spotlight and FSEvents from locking the temporary staging volume."""
    try:
        (mount_dir / ".metadata_never_index").touch()
        fsevents_dir = mount_dir / ".fseventsd"
        fsevents_dir.mkdir(parents=True, exist_ok=True)
        (fsevents_dir / "no_log").touch()
    except OSError:
        pass
    mdutil = shutil.which("mdutil")
    if mdutil:
        subprocess.run(
            [mdutil, "-i", "off", str(mount_dir)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def copy_app_bundle(source: Path, destination: Path) -> None:
    ditto = shutil.which("ditto")
    if ditto:
        subprocess.run([ditto, str(source), str(destination)], check=True)
    else:
        shutil.copytree(source, destination, symlinks=True)


def create_dmg(app_bundle: Path, work_dir: Path, output_dmg: Path, *, attempts: int = 3) -> Path:
    """Create a compressed drag-and-drop .dmg containing Wisc.app and /Applications link."""
    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        raise RuntimeError("macOS hdiutil is required to build .dmg installers, or use --portable-only.")

    size_mb = estimate_dmg_size_mb(app_bundle)
    sparse_path = work_dir / f"{APP_NAME}.sparseimage"
    mount_dir = work_dir / "dmg-mount"

    for attempt in range(1, attempts + 1):
        if mount_dir.exists() and os.path.ismount(mount_dir):
            try:
                detach_dmg(hdiutil, str(mount_dir), attempts=2)
            except subprocess.CalledProcessError:
                pass
        shutil.rmtree(mount_dir, ignore_errors=True)
        sparse_path.unlink(missing_ok=True)
        output_dmg.unlink(missing_ok=True)

        try:
            subprocess.run(
                [
                    hdiutil, "create",
                    "-size", f"{size_mb}m",
                    "-fs", "HFS+",
                    "-volname", APP_NAME,
                    "-type", "SPARSE",
                    "-ov",
                    str(sparse_path),
                ],
                check=True,
            )
            mount_dir.mkdir(parents=True, exist_ok=True)

            attached_target: str | None = None
            try:
                attached_target = attach_dmg(hdiutil, sparse_path, mount_dir)
                _suppress_volume_indexing(mount_dir)
                copy_app_bundle(app_bundle, mount_dir / app_bundle.name)
                os.symlink("/Applications", mount_dir / "Applications")
                if hasattr(os, "sync"):
                    os.sync()
                detach_dmg(hdiutil, attached_target)
                attached_target = None
            finally:
                if attached_target is not None:
                    try:
                        detach_dmg(hdiutil, attached_target, attempts=3)
                    except subprocess.CalledProcessError:
                        pass

            subprocess.run(
                [
                    hdiutil, "convert",
                    str(sparse_path),
                    "-format", "UDZO",
                    "-imagekey", "zlib-level=9",
                    "-ov",
                    "-o", str(output_dmg),
                ],
                check=True,
            )
            if not output_dmg.is_file():
                raise RuntimeError("hdiutil did not produce the expected .dmg.")
            return output_dmg
        except (subprocess.CalledProcessError, OSError):
            if attempt == attempts:
                raise
            time.sleep(attempt * 2)
        finally:
            shutil.rmtree(mount_dir, ignore_errors=True)
            sparse_path.unlink(missing_ok=True)

    raise RuntimeError("hdiutil did not produce the expected .dmg.")


def verify_packages(archive: Path, dmg: Path | None, version: str, work_dir: Path) -> None:
    """Check the update archive and launch a freshly installed copy of the app."""
    from threading import Event

    from wisc.services.updates import extract_macos_app_bundle, verify_macos_app_bundle

    with TemporaryDirectory(dir=work_dir, prefix="verify-macos-") as directory:
        check_dir = Path(directory).resolve()
        staged = check_dir / "portable"
        print(f"Verifying update archive {archive.name}.", flush=True)
        extract_macos_app_bundle(archive, staged, version, Event())
        app_bundle = staged / f"{APP_NAME}.app"
        smoke_test_bundle(app_bundle, work_dir)
        if dmg is not None:
            print(f"Verifying installation from {dmg.name}.", flush=True)
            hdiutil = shutil.which("hdiutil")
            if not hdiutil:
                raise RuntimeError("macOS hdiutil is required to verify the .dmg installer.")
            mount_dir = check_dir / "volume"
            mount_dir.mkdir()
            device = attach_dmg(hdiutil, dmg, mount_dir, read_only=True)
            try:
                if (mount_dir / "Applications").readlink() != Path("/Applications"):
                    raise RuntimeError("The .dmg is missing its /Applications shortcut.")
                app_bundle = check_dir / "Applications" / app_bundle.name
                app_bundle.parent.mkdir()
                copy_app_bundle(mount_dir / app_bundle.name, app_bundle)
            finally:
                detach_dmg(hdiutil, device)
            verify_macos_app_bundle(app_bundle, version)
            smoke_test_bundle(app_bundle, work_dir)


def build(version: str, *, arch: str | None = None, portable_only: bool = False, skip_codesign: bool = False) -> list[Path]:
    version, numeric_version = parse_version(version)
    target_arch = arch or default_arch()
    if target_arch not in ARCH_SPECS:
        raise ValueError(f"Unsupported macOS architecture: {target_arch}")
    expected_machine, pyinstaller_arch, go_arch, artifact_tag = ARCH_SPECS[target_arch]
    host_machine = (platform.machine() or "").lower()
    if host_machine == "aarch64":
        host_machine = "arm64"
    if sys.platform != "darwin" or struct.calcsize("P") != 8 or host_machine != expected_machine:
        raise RuntimeError(f"Build {artifact_tag} packages with a macOS {expected_machine} Python installation.")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from tools.build_bundle import build_launcher_bundle
    from tools.build_updater import build_updater
    updater = build_updater(arch=go_arch)

    assets = PROJECT_ROOT / ".assets"
    bridge = PROJECT_ROOT / "tools" / "wisc-skin-bridge" / "wisc-skin-bridge.jar"
    icon_png = assets / "icons" / "wisc.png"
    for required in (icon_png, bridge):
        if not required.is_file():
            raise RuntimeError(f"Required release asset is missing: {required}")

    work_dir = PROJECT_ROOT / "build" / artifact_tag
    output_dir = PROJECT_ROOT / "dist"
    for directory in (work_dir, work_dir / "build", work_dir / "dist", output_dir):
        check_build_directory(directory)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    icns_path = create_icns(icon_png, work_dir)

    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onedir", "--windowed",
        "--name", APP_NAME,
        "--target-arch", pyinstaller_arch,
        "--osx-bundle-identifier", BUNDLE_IDENTIFIER,
        "--icon", str(icns_path),
        "--add-data", f"{assets}{os.pathsep}.assets",
        "--add-data", f"{bridge}{os.pathsep}tools/wisc-skin-bridge",
        "--distpath", str(work_dir / "dist"),
        "--workpath", str(work_dir / "build"),
        "--specpath", str(work_dir),
        "--clean",
        "--paths", str(PROJECT_ROOT),
        "--collect-submodules", "minecraft_launcher_lib",
        "--collect-submodules", "keyring.backends",
        "--copy-metadata", "keyring",
    ]
    build_launcher_bundle(command, PROJECT_ROOT / "main.py", work_dir)

    app_bundle = work_dir / "dist" / f"{APP_NAME}.app"
    macos_dir = app_bundle / "Contents" / "MacOS"
    resources = app_bundle / "Contents" / "Resources"
    launcher_bin = macos_dir / APP_NAME
    if not app_bundle.is_dir() or not launcher_bin.is_file():
        raise RuntimeError("PyInstaller did not produce the macOS .app bundle.")

    os.chmod(launcher_bin, 0o755)
    for filename in ("LICENSE", "README.md"):
        shutil.copy2(PROJECT_ROOT / filename, resources / filename)
    (resources / "VERSION").write_text(f"{version}\n", encoding="utf-8", newline="\n")
    updater_dst = macos_dir / "updater"
    shutil.copy2(updater, updater_dst)
    os.chmod(updater_dst, 0o755)

    patch_info_plist(app_bundle / "Contents" / "Info.plist", version, numeric_version)
    verify_macos_runtime(app_bundle, expected_machine)

    from wisc.services.update_blocks import write_blockmap

    if not skip_codesign:
        adhoc_codesign(app_bundle)

    archive_name = f"{APP_NAME}-{version}-{artifact_tag}.tar.gz"
    archive = create_tar_gz(app_bundle, output_dir / archive_name)
    packages = [archive]

    dmg_path = None
    if not portable_only:
        dmg_path = output_dir / f"{APP_NAME}-{version}-{artifact_tag}.dmg"
        packages.append(create_dmg(app_bundle, work_dir, dmg_path))

    if skip_codesign:
        smoke_test_bundle(app_bundle, work_dir)
    else:
        verify_packages(archive, dmg_path, version, work_dir)

    blockmaps = [write_blockmap(package) for package in packages]
    packages.extend(blockmaps)

    checksum_lines = []
    for package in packages:
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksum_lines.append(f"{digest}  {package.name}\n")
    (output_dir / "SHA256SUMS.txt").write_text("".join(checksum_lines), encoding="utf-8", newline="\n")
    return packages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="Package version (defaults to the VERSION file)")
    parser.add_argument("--arch", choices=tuple(ARCH_SPECS), help="Target macOS architecture (defaults to host)")
    parser.add_argument("--portable-only", action="store_true", help="Build only the .tar.gz archive")
    parser.add_argument("--skip-codesign", action="store_true", help="Skip ad-hoc signing and package signature checks")
    args = parser.parse_args()
    try:
        version = args.version if args.version is not None else read_project_version()
        parse_version(version)
        packages = build(version, arch=args.arch, portable_only=args.portable_only, skip_codesign=args.skip_codesign)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")
    for package in packages:
        print(f"Built: {package}")
    print(f"Checksums: {PROJECT_ROOT / 'dist' / 'SHA256SUMS.txt'}")


if __name__ == "__main__":
    main()
