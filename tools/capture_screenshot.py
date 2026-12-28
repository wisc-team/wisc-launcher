"""Capture the PyQt6 launcher with sample data in offscreen mode."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def capture(output: Path, *, route: str = "home", width: int = 1100, height: int = 650) -> None:
    import minecraft_launcher_lib

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = "2"
    with tempfile.TemporaryDirectory() as directory, patch.object(
        minecraft_launcher_lib.utils, "get_minecraft_directory", return_value=directory
    ):
        with ExitStack() as scope:
            _capture_window(output, route, width, height, scope, Path(directory))


def _capture_window(output: Path, route: str, width: int, height: int, scope: ExitStack, root: Path) -> None:
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))

    from PyQt6.QtWidgets import QApplication
    from wisc.app import QtLauncherWindow, preview_profiles
    from wisc.ui.theme import install_fonts

    app = QApplication([])
    install_fonts()
    profiles = preview_profiles()
    scope.enter_context(patch("wisc.ui.updates.UpdateController.startup"))
    scope.enter_context(patch("wisc.core.storage.get_active_account",
                              return_value={"type": "offline", "username": "Player", "id": "preview"}))
    if route == "mods":
        from wisc.core.paths import ASSETS_DIR
        profile = next(p for p in profiles if p.id == "fabric")
        instance = root / "instances" / profile.id
        instance.mkdir(parents=True)
        record = {"id": profile.id, "name": profile.name, "loader": profile.loader,
                  "minecraft_version": profile.version, "icon": str(profile.icon),
                  "game_directory": str(instance), "is_instance": True}
        scope.enter_context(patch("wisc.core.storage.load_installations", return_value=[record]))
        samples = [
            ("Trail Markers", "Save waypoints and find your way home.", "grass_block"),
            ("Better Storage", "Sort chests and search nearby inventories.", "chest"),
            ("Crystal Caves", "Discover new underground biomes.", "diamond_ore"),
            ("Crafting Guide", "Browse recipes while you build.", "crafting_table"),
            ("Clear Glass", "Connect glass textures across windows.", "glass"),
            ("Furnace Timer", "Track smelting progress from your HUD.", "furnace"),
        ]
        hits = [{"project_id": icon, "title": title, "description": description,
                 "icon_url": str(ASSETS_DIR / "icons" / "icon_blocks" / f"{icon}.png"),
                 "downloads": 125000 // (i + 1)} for i, (title, description, icon) in enumerate(samples)]
        scope.enter_context(patch("wisc.mods.platform.ModPlatformClient.search", return_value={"hits": hits}))
    elif route == "skins":
        from wisc.services.skins import SkinRenderer, get_default_skin
        from wisc.ui.skins import _SkinState
        state = _SkinState({"id": "preview", "type": "wisc", "username": "Player"}, {},
                           SkinRenderer(get_default_skin()), "Classic")
        scope.enter_context(patch("wisc.ui.skins._require_account", return_value=state.account))
        scope.enter_context(patch("wisc.ui.skins._load_skin_state", return_value=state))
        scope.enter_context(patch("wisc.ui.skins.SkinsPage._sync"))
    window = QtLauncherWindow(profiles=profiles, play_intro=False)
    window.resize(width, height)
    window.show()
    app.processEvents()

    if route in ("options_updates", "options_accounts", "options_about"):
        window.navigate("options")
        app.processEvents()
        window.options.show_subpage(route)
    elif route != "home":
        window.navigate(route)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.05)

    if route == "mods" and not window.mods.list.model().rowCount():
        raise RuntimeError("Sample mod results did not render")
    if route == "skins" and (window.skins._state is None or window.skins.preview._frame is None):
        raise RuntimeError("Sample skin did not render")
    pixmap = window.grab()
    if pixmap.width() < width * 2 or pixmap.height() < height * 2:
        raise RuntimeError("Launcher preview did not render at double resolution")
    output.parent.mkdir(parents=True, exist_ok=True)
    if not pixmap.save(str(output), "PNG"):
        raise RuntimeError(f"Failed to save screenshot to {output}")
    window._shutdown()
    print(f"Screenshot saved: {output} ({output.stat().st_size:,} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "dist/wisc-home.png")
    parser.add_argument("--browser", help="Unused; kept for CLI compatibility")
    parser.add_argument("--checksum-file", type=Path, help="Add the PNG to an existing SHA256SUMS.txt")
    parser.add_argument(
        "--route",
        default="home",
        choices=("home", "installations", "mods", "skins", "options",
                 "options_updates", "options_accounts", "options_about"),
        help="Launcher page to capture using isolated sample data",
    )
    parser.add_argument("--width", type=int, default=1100)
    parser.add_argument("--height", type=int, default=650)
    args = parser.parse_args()

    capture(args.output.resolve(), route=args.route, width=args.width, height=args.height)
    if args.checksum_file:
        lines = args.checksum_file.read_text(encoding="utf-8").splitlines()
        lines = [line for line in lines if line.split("  ", 1)[-1] != args.output.name]
        digest = hashlib.sha256(args.output.read_bytes()).hexdigest()
        lines.append(f"{digest}  {args.output.name}")
        args.checksum_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
