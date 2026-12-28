"""Build a launcher bundle without embedding credentials."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess


def build_launcher_bundle(command: list[str], entry_point: Path, work_dir: Path) -> None:
    env = os.environ.copy()
    for name in ("WISC_BUILD_CURSEFORGE_API_KEY", "WISC_CURSEFORGE_API_KEY", "GR8_CURSEFORGE_API_KEY"):
        env.pop(name, None)
    subprocess.run([*command, str(entry_point)], cwd=work_dir, env=env, check=True)
