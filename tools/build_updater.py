"""Compile the standalone update helper for Windows (.NET) or Unix (Go)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def build_updater(output: Path | None = None, *, arch: str | None = None) -> Path:
    if os.name == "nt":
        output = (output or ROOT / "build" / "updater" / "updater.exe").absolute()
        if output.resolve() != output or not output.is_relative_to(ROOT):
            raise RuntimeError("Updater build output must stay inside the workspace.")
        compiler = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        if not compiler.is_file():
            raise RuntimeError("The Windows .NET Framework C# compiler is unavailable.")
        output.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([
            str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
            "/warnaserror+", f"/out:{output}",
            f"/win32icon:{ROOT / '.assets' / 'icons' / 'wisc.ico'}",
            f"/win32manifest:{ROOT / 'tools' / 'updater' / 'app.manifest'}",
            f"/resource:{ROOT / '.assets' / 'icons' / 'wisc_mark.png'},wisc_mark.png",
            "/reference:System.dll", "/reference:System.Core.dll", "/reference:System.Drawing.dll",
            "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll",
            str(ROOT / "tools" / "updater" / "Program.cs"),
        ], cwd=ROOT, check=True)
        return output

    if sys.platform.startswith("linux") or sys.platform == "darwin":
        output = (output or ROOT / "build" / "updater" / "updater").absolute()
        if output.resolve() != output or not output.is_relative_to(ROOT):
            raise RuntimeError("Updater build output must stay inside the workspace.")
        go_bin = shutil.which("go")
        if not go_bin:
            raise RuntimeError("Install Go to compile the updater helper.")
        output.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["CGO_ENABLED"] = "0"
        if sys.platform == "darwin":
            env["GOOS"] = "darwin"
            if arch:
                env["GOARCH"] = arch
            else:
                machine = (platform.machine() or "").lower()
                env["GOARCH"] = "arm64" if machine in ("arm64", "aarch64") else "amd64"
        subprocess.run(
            [go_bin, "build", "-trimpath", "-ldflags=-s -w", "-o", str(output), "."],
            cwd=ROOT / "tools" / "updater" / "linux",
            env=env,
            check=True,
        )
        os.chmod(output, 0o755)
        return output

    raise RuntimeError(f"Unsupported updater build platform: {sys.platform}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--arch", choices=("amd64", "arm64"))
    args = parser.parse_args()
    print(build_updater(args.output, arch=args.arch))
