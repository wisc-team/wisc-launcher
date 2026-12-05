"""Build a Linux x64 portable .tar.gz bundle and AppImage."""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "Wisc"
VERSION_PATTERN = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
)
DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=Wisc
Comment=Modern Minecraft Java Edition launcher
Exec=Wisc %U
Icon=wisc
Categories=Game;
StartupWMClass=Wisc
Terminal=false
"""
APPRUN_SCRIPT = """#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/Wisc" "$@"
"""
DEB_DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=Wisc
Comment=Modern Minecraft Java Edition launcher
Exec=/opt/wisc/Wisc %U
Icon=wisc
Categories=Game;
StartupWMClass=Wisc
Terminal=false
"""


def parse_version(value: str) -> str:
    """Validate and normalize a release version string."""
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
    return value.removeprefix("v")


def read_project_version(path: Path | None = None) -> str:
    """Read the version selected for the next release, including UTF-8 BOM files."""
    path = path if path is not None else PROJECT_ROOT / "VERSION"
    return parse_version(path.read_text(encoding="utf-8-sig").strip())


def find_appimagetool(explicit_path: str | None) -> Path:
    candidates = [
        explicit_path,
        os.environ.get("APPIMAGETOOL_PATH"),
        shutil.which("appimagetool"),
        shutil.which("appimagetool-x86_64.AppImage"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()
    raise RuntimeError(
        "Install appimagetool and pass --appimagetool PATH, set APPIMAGETOOL_PATH, "
        "or use --portable-only to build just the .tar.gz."
    )


def check_build_directory(path: Path) -> None:
    if path.resolve() != path or not path.is_relative_to(PROJECT_ROOT):
        raise RuntimeError(f"Build directory must stay inside the workspace: {path}")


def create_tar_gz(app_dir: Path, output_archive: Path) -> Path:
    """Archive app_dir under its directory name while preserving POSIX permissions."""
    with tarfile.open(output_archive, "w:gz") as archive:
        archive.add(app_dir, arcname=app_dir.name, recursive=True)
    return output_archive


def dereference_symlinks(app_dir: Path) -> None:
    """Replace internal PyInstaller symlinks with regular files for updater safety."""
    root = app_dir.resolve()
    for current_root, dirs, files in os.walk(app_dir, topdown=True, followlinks=False):
        current = Path(current_root)
        for name in list(dirs) + list(files):
            entry = current / name
            if not entry.is_symlink():
                continue
            target = entry.resolve(strict=True)
            if not target.is_relative_to(root):
                raise RuntimeError(f"Packaged symlink escapes bundle directory: {entry}")
            if target.is_dir():
                entry.unlink()
                shutil.copytree(target, entry, symlinks=False)
                if name in dirs:
                    dirs.remove(name)
            else:
                entry.unlink()
                shutil.copy2(target, entry)


def prepare_appdir(app_dir: Path, appdir: Path, icon_path: Path) -> Path:
    """Populate a standard AppDir layout from the PyInstaller onedir bundle."""
    if appdir.exists():
        shutil.rmtree(appdir)
    usr_bin = appdir / "usr" / "bin"
    apps_dir = appdir / "usr" / "share" / "applications"
    icons_dir = appdir / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps"
    usr_bin.parent.mkdir(parents=True, exist_ok=True)
    apps_dir.mkdir(parents=True, exist_ok=True)
    icons_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(app_dir, usr_bin, symlinks=False)

    apprun = appdir / "AppRun"
    apprun.write_text(APPRUN_SCRIPT, encoding="utf-8", newline="\n")
    os.chmod(apprun, 0o755)

    for desktop_target in (appdir / "wisc.desktop", apps_dir / "wisc.desktop"):
        desktop_target.write_text(DESKTOP_ENTRY, encoding="utf-8", newline="\n")

    for icon_target in (appdir / "wisc.png", appdir / ".DirIcon", icons_dir / "wisc.png"):
        shutil.copy2(icon_path, icon_target)

    return appdir


def deb_version_string(version: str) -> str:
    """Convert SemVer prerelease '-' to Debian '~' so upgrades sort properly."""
    return version.replace("-", "~", 1)


def build_deb(app_dir: Path, version: str, icon_path: Path, work_dir: Path, output_dir: Path) -> Path:
    """Build a Debian/Ubuntu/Mint .deb package installing into /opt/wisc."""
    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise RuntimeError("Install dpkg-deb (dpkg) to build .deb packages, or use --portable-only.")

    stage = work_dir / "deb-stage"
    if stage.exists():
        shutil.rmtree(stage)

    debian_dir = stage / "DEBIAN"
    opt_dir = stage / "opt" / "wisc"
    usr_bin = stage / "usr" / "bin"
    apps_dir = stage / "usr" / "share" / "applications"
    icons_dir = stage / "usr" / "share" / "icons" / "hicolor" / "256x256" / "apps"
    for folder in (debian_dir, opt_dir.parent, usr_bin, apps_dir, icons_dir):
        folder.mkdir(parents=True, exist_ok=True)
    os.chmod(debian_dir, 0o755)

    shutil.copytree(app_dir, opt_dir, symlinks=False)
    os.chmod(opt_dir / APP_NAME, 0o755)
    os.chmod(opt_dir / "updater", 0o755)
    os.symlink("/opt/wisc/Wisc", usr_bin / "wisc")

    (apps_dir / "wisc.desktop").write_text(DEB_DESKTOP_ENTRY, encoding="utf-8", newline="\n")
    shutil.copy2(icon_path, icons_dir / "wisc.png")

    installed_kb = max(1, sum(p.stat().st_size for p in stage.rglob("*") if p.is_file() and not p.is_symlink()) // 1024)
    control = (
        f"Package: wisc-launcher\n"
        f"Version: {deb_version_string(version)}\n"
        f"Section: games\n"
        f"Priority: optional\n"
        f"Architecture: amd64\n"
        f"Installed-Size: {installed_kb}\n"
        f"Maintainer: Wisc Team <https://github.com/wisc-team/wisc-launcher>\n"
        f"Depends: libxcb-cursor0, libxcb-icccm4, libxcb-keysyms1, libxcb-shape0, libxkbcommon-x11-0, libegl1, libgl1\n"
        f"Description: Modern Minecraft Java Edition launcher\n"
        f" Wisc is a PyQt6 Minecraft Java Edition launcher with profile management,\n"
        f" Modrinth/CurseForge mod and modpack discovery, and offline/Microsoft accounts.\n"
    )
    (debian_dir / "control").write_text(control, encoding="utf-8", newline="\n")

    deb_path = output_dir / f"{APP_NAME}-{version}-linux-amd64.deb"
    deb_path.unlink(missing_ok=True)
    subprocess.run([dpkg_deb, "--build", "--root-owner-group", str(stage), str(deb_path)], check=True)
    if not deb_path.is_file():
        raise RuntimeError("dpkg-deb did not produce the expected .deb package.")
    return deb_path


def build(version: str, appimagetool: Path | None) -> list[Path]:
    version = parse_version(version)
    if not sys.platform.startswith("linux") or struct.calcsize("P") != 8 or platform.machine() not in ("x86_64", "AMD64"):
        raise RuntimeError("Build Linux x64 packages with a Linux x64 Python installation.")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from tools.build_bundle import build_launcher_bundle
    from tools.build_updater import build_updater
    updater = build_updater()

    assets = PROJECT_ROOT / ".assets"
    bridge = PROJECT_ROOT / "tools" / "wisc-skin-bridge" / "wisc-skin-bridge.jar"
    icon = assets / "icons" / "wisc.png"
    for required in (icon, bridge):
        if not required.is_file():
            raise RuntimeError(f"Required release asset is missing: {required}")

    work_dir = PROJECT_ROOT / "build" / "linux"
    output_dir = PROJECT_ROOT / "dist"
    for directory in (work_dir, work_dir / "build", work_dir / "dist", output_dir):
        check_build_directory(directory)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    command = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onedir", "--windowed",
        "--name", APP_NAME,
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

    app_dir = work_dir / "dist" / APP_NAME
    launcher_bin = app_dir / APP_NAME
    if not launcher_bin.is_file():
        raise RuntimeError("The pack command did not produce the launcher executable.")
    dereference_symlinks(app_dir)
    os.chmod(launcher_bin, 0o755)
    for filename in ("LICENSE", "README.md"):
        shutil.copy2(PROJECT_ROOT / filename, app_dir / filename)
    (app_dir / "VERSION").write_text(f"{version}\n", encoding="utf-8", newline="\n")
    updater_dst = app_dir / "updater"
    shutil.copy2(updater, updater_dst)
    os.chmod(updater_dst, 0o755)

    from wisc.services.update_blocks import write_blockmap
    from wisc.services.updates import generate_manifest
    generate_manifest(app_dir, version)

    archive_name = f"{APP_NAME}-{version}-linux-x64.tar.gz"
    archive = create_tar_gz(app_dir, output_dir / archive_name)
    packages = [archive]

    if appimagetool is not None:
        appdir = prepare_appdir(app_dir, work_dir / f"{APP_NAME}.AppDir", icon)
        appimage_path = output_dir / f"{APP_NAME}-{version}-linux-x86_64.AppImage"
        appimage_path.unlink(missing_ok=True)
        env = os.environ.copy()
        env["ARCH"] = "x86_64"
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        subprocess.run(
            [str(appimagetool), str(appdir), str(appimage_path)],
            cwd=work_dir,
            env=env,
            check=True,
        )
        if not appimage_path.is_file():
            raise RuntimeError("appimagetool did not produce the expected AppImage.")
        os.chmod(appimage_path, 0o755)
        packages.append(appimage_path)

        packages.append(build_deb(app_dir, version, icon, work_dir, output_dir))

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
    parser.add_argument("--appimagetool", help="Path to appimagetool")
    parser.add_argument("--portable-only", action="store_true")
    args = parser.parse_args()
    try:
        version = args.version if args.version is not None else read_project_version()
        parse_version(version)
        appimagetool = None if args.portable_only else find_appimagetool(args.appimagetool)
        packages = build(version, appimagetool)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")
    for package in packages:
        print(f"Built: {package}")
    print(f"Checksums: {PROJECT_ROOT / 'dist' / 'SHA256SUMS.txt'}")


if __name__ == "__main__":
    main()
