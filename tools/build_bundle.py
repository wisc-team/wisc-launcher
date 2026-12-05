"""Build a launcher bundle with optional release configuration."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def build_launcher_bundle(command: list[str], entry_point: Path, work_dir: Path) -> None:
    env = os.environ.copy()
    api_key = env.pop("WISC_BUILD_CURSEFORGE_API_KEY", "").strip()
    if not api_key:
        subprocess.run([*command, str(entry_point)], cwd=work_dir, env=env, check=True)
        return
    if any(not 33 <= ord(char) <= 126 for char in api_key):
        raise ValueError("WISC_BUILD_CURSEFORGE_API_KEY must be a single printable API key.")

    # Generate a module for PyInstaller to compile into the bundle.
    with TemporaryDirectory(dir=work_dir, prefix="release-config-") as directory:
        module = Path(directory) / "_wisc_release_config.py"
        module.write_text(f"CURSEFORGE_API_KEY = {api_key!r}\n", encoding="utf-8")
        subprocess.run(
            [*command, "--paths", directory, "--hidden-import", module.stem, str(entry_point)],
            cwd=work_dir, env=env, check=True,
        )
