"""Build a macOS (x64 or arm64) .app bundle, .tar.gz update archive, and .dmg installer."""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from pathlib import Path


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
    info["NSHighResolutionCapable"] = True
    with plist_path.open("wb") as stream:
        plistlib.dump(info, stream)


def default_arch() -> str:
    machine = (platform.machine() or "").lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x64"


def adhoc_codesign(app_bundle: Path) -> None:
    """Apply a free ad-hoc code signature to nested helpers and the .app bundle."""
    codesign = shutil.which("codesign")
    if not codesign:
        raise RuntimeError("macOS codesign tool is unavailable.")
    updater_bin = app_bundle / "Contents" / "MacOS" / "updater"
    if updater_bin.is_file():
        subprocess.run(
            [codesign, "--force", "--sign", "-", str(updater_bin)],
            check=True,
        )
    subprocess.run(
        [codesign, "--force", "--deep", "--sign", "-", str(app_bundle)],
        check=True,
    )
    subprocess.run(
        [codesign, "--verify", "--deep", "--strict", str(app_bundle)],
        check=True,
    )


def create_tar_gz(app_bundle: Path, output_archive: Path) -> Path:
    """Archive Wisc.app preserving symlinks and POSIX permissions for auto-updates."""
    with tarfile.open(output_archive, "w:gz", dereference=False) as archive:
        archive.add(app_bundle, arcname=app_bundle.name, recursive=True)
    return output_archive


def create_dmg(app_bundle: Path, work_dir: Path, output_dmg: Path) -> Path:
    """Create a compressed drag-and-drop .dmg containing Wisc.app and /Applications link."""
    hdiutil = shutil.which("hdiutil")
    if not hdiutil:
        raise RuntimeError("macOS hdiutil is required to build .dmg installers, or use --portable-only.")
    stage = work_dir / "dmg-stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True, exist_ok=True)
    shutil.copytree(app_bundle, stage / app_bundle.name, symlinks=True)
    os.symlink("/Applications", stage / "Applications")

    output_dmg.unlink(missing_ok=True)
    subprocess.run(
        [
            hdiutil, "create",
            "-volname", APP_NAME,
            "-srcfolder", str(stage),
            "-ov",
            "-format", "UDZO",
            str(output_dmg),
        ],
        check=True,
    )
    if not output_dmg.is_file():
        raise RuntimeError("hdiutil did not produce the expected .dmg.")
    return output_dmg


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
    launcher_bin = macos_dir / APP_NAME
    if not app_bundle.is_dir() or not launcher_bin.is_file():
        raise RuntimeError("PyInstaller did not produce the macOS .app bundle.")

    os.chmod(launcher_bin, 0o755)
    for filename in ("LICENSE", "README.md"):
        shutil.copy2(PROJECT_ROOT / filename, macos_dir / filename)
    (macos_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8", newline="\n")
    updater_dst = macos_dir / "updater"
    shutil.copy2(updater, updater_dst)
    os.chmod(updater_dst, 0o755)

    patch_info_plist(app_bundle / "Contents" / "Info.plist", version, numeric_version)

    from wisc.services.update_blocks import write_blockmap
    from wisc.services.updates import generate_manifest
    generate_manifest(macos_dir, version)

    if not skip_codesign:
        adhoc_codesign(app_bundle)

    archive_name = f"{APP_NAME}-{version}-{artifact_tag}.tar.gz"
    archive = create_tar_gz(app_bundle, output_dir / archive_name)
    packages = [archive]

    if not portable_only:
        dmg_path = output_dir / f"{APP_NAME}-{version}-{artifact_tag}.dmg"
        packages.append(create_dmg(app_bundle, work_dir, dmg_path))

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
    parser.add_argument("--skip-codesign", action="store_true", help="Skip ad-hoc codesign verification")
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
