"""Build a Linux x64 portable .tar.gz bundle."""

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


def build(version: str) -> list[Path]:
    version = parse_version(version)
    if not sys.platform.startswith("linux") or struct.calcsize("P") != 8 or platform.machine() not in ("x86_64", "AMD64"):
        raise RuntimeError("Build Linux x64 packages with a Linux x64 Python installation.")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from tools.build_updater import build_updater
    updater = build_updater()

    assets = PROJECT_ROOT / ".assets"
    bridge = PROJECT_ROOT / "tools" / "wisc-skin-bridge" / "wisc-skin-bridge.jar"
    if not bridge.is_file():
        raise RuntimeError(f"Required release asset is missing: {bridge}")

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
        str(PROJECT_ROOT / "main.py"),
    ]
    subprocess.run(command, cwd=work_dir, check=True)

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

    from wisc.services.updates import generate_manifest
    generate_manifest(app_dir, version)

    archive_name = f"{APP_NAME}-{version}-linux-x64.tar.gz"
    archive = create_tar_gz(app_dir, output_dir / archive_name)
    packages = [archive]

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
    args = parser.parse_args()
    try:
        version = args.version if args.version is not None else read_project_version()
        parse_version(version)
        packages = build(version)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Build failed: {error}\n")
    for package in packages:
        print(f"Built: {package}")
    print(f"Checksums: {PROJECT_ROOT / 'dist' / 'SHA256SUMS.txt'}")


if __name__ == "__main__":
    main()
