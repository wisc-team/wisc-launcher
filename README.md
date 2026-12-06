<div align="center">
  <img src=".assets/icons/wisc.png" alt="Wisc logo" width="140">
  <h1>Wisc · Minecraft Java Edition Launcher</h1>
  <p><strong>The quietest way into Minecraft.</strong></p>
  <p>
    <a href="https://wisc.is-a.software"><img src="https://img.shields.io/badge/Website-wisc.is--a.software-182842?style=for-the-badge" alt="Visit the official Wisc website"></a>
    <a href="https://github.com/wisc-team/wisc-launcher/releases/latest"><img src="https://img.shields.io/github/v/release/wisc-team/wisc-launcher?label=Download&style=for-the-badge&logo=github&logoColor=white&color=182842" alt="Download the latest Wisc release"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-GPLv3-f5de9a?style=for-the-badge" alt="Licensed under GNU GPL v3"></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Built with Python 3.10 or newer"></a>
    <a href="https://www.riverbankcomputing.com/software/pyqt/"><img src="https://img.shields.io/badge/UI-PyQt6-41CD52?style=for-the-badge&logo=qt&logoColor=white" alt="User interface built with PyQt6"></a>
  </p>
  <p>
    <a href="https://wisc.is-a.software">Website</a> ·
    <a href="#features">Features</a> ·
    <a href="#download-wisc">Download</a> ·
    <a href="#run-from-source">Run from source</a> ·
    <a href="#frequently-asked-questions">FAQ</a> ·
    <a href="#contributing-and-community">Community</a>
  </p>
</div>

**Wisc** is a free, open-source **Minecraft Java Edition launcher** built with Python and **PyQt6**. Visit the [official Wisc website](https://wisc.is-a.software) for downloads and details, install vanilla releases and snapshots, create modded profiles with **Fabric, Forge, NeoForge, or Quilt**, browse **Mods, Modpacks, Shaders, and Texture Packs**, and preview **3D OpenGL skins** in a frosted-glass, Minecraft-inspired desktop interface.

## Launcher preview

![Wisc home screen with version artwork, frosted glass chrome, profile details, and the launch bar](https://raw.githubusercontent.com/wisc-team/wisc-launcher/launcher-preview/wisc-home.png)

<p align="center"><em>Automatically captured from the latest successful main build. Bundled previews: <a href="docs/screenshots/wisc-qt-home.png">Home</a> · <a href="docs/screenshots/wisc-qt-library.png">Library</a> · <a href="docs/screenshots/wisc-qt-mods.png">Mods</a> · <a href="docs/screenshots/wisc-qt-skins.png">Skins</a>.</em></p>

## Features

| Feature | What you can do |
| --- | --- |
| **Minecraft versions & mod loaders** | Install and launch vanilla releases, snapshots, **Fabric, Forge, NeoForge, and Quilt**. Use the Latest Release shortcut or pin any profile to a specific version. |
| **Profiles & instances** | Keep game folders separate, customize icons and banners, duplicate, repair, or reorder profiles, and automatically discover/import official Minecraft launcher profiles and local `.minecraft` instances. |
| **[Mods, Modpacks, Shaders & Texture Packs](docs/mods.md)** | Search **Modrinth** and **CurseForge** with detail pages, galleries, and version history. Manage local JARs, enable/disable mods, remove with Undo, check updates, import `.mrpack` / CurseForge modpack ZIPs into separate instances, and install compatible shader and texture packs. |
| **3D OpenGL Skins & Accounts** | Sign in with **Ely.by** (with 2FA support) or play **Offline**. Inspect skins in a hardware-accelerated **OpenGL 3D viewer** (with software fallback) featuring idle breathing, glances, cape movement, optional cursor tracking, drag inertia, and 3D/Front/Back views. Upload local skins and capes for offline accounts, and apply Ely.by skins in-game via the bundled Java skin bridge. |
| **[Java & Performance tuning](docs/performance.md)** | Automatically download the matching Mojang Java runtime per Minecraft version. Configure RAM within detected system limits, **Auto (Max FPS)** optimization (Generational ZGC on Java 21+ or tuned G1GC), Aikar's Flags, Shenandoah GC, **Process Priority** (with Windows 11 Efficiency Mode opt-out), and **Prefer dedicated GPU** on Windows hybrid-graphics systems. |
| **Game Logs & Diagnostics** | Stream live stdout/stderr in an independent **Game Logs** window (`Ctrl+L`) with color-coded levels, search filtering, an **Errors** toggle, and a **First error** jump. Start with `--perf` to profile UI stalls and memory, or use **Copy Info** in **Settings > About**. |
| **[Discord Rich Presence](docs/discord-presence.md)** | Display your current launcher page or **Playing Minecraft** with version, mod loader, enabled mod count, elapsed time, and player skin portrait, with privacy toggles in **Options > Launcher**. |
| **[Auto-Updates](docs/updater.md) & Offline Play** | Check and download launcher updates automatically in the background with a dedicated **Update Ready** screen and **What's New** release notes. Launch already-installed versions and reuse cached skins offline. |
| **[Frosted-Glass UI & Themes](docs/appearance.md)** | Navigate via the left icon rail (`Ctrl+1`–`Ctrl+5`), universal Back button, radial page reveals, and smooth scrolling. Persistent version artwork spans every page alongside selectable Minecraft themes and customizable glass opacity, blur, corners, and motion under **Options > UI**. |

## Download Wisc

**[Download the latest release →](https://github.com/wisc-team/wisc-launcher/releases/latest)** · **[Official website →](https://wisc.is-a.software)**

Prebuilt packages do not require Python; Wisc also downloads the required Java runtime automatically when launching a version:

- **Windows (x64):** Portable ZIP (`Wisc-*-windows-x64.zip`) or Windows Installer (`Wisc-*-windows-x64-setup.exe`).
- **Linux (x64):** Portable archive (`Wisc-*-linux-x64.tar.gz`), `AppImage`, or `.deb` package.

Visit [all releases and changelogs](https://github.com/wisc-team/wisc-launcher/releases) for earlier builds and release notes. For local packaging and automated GitHub releases, see the [build and release guide](docs/releasing.md).

## Run from source

### Requirements

- **Python 3.10 or newer** (Windows packaging uses x64 Python 3.14)
- **Java** compatible with your chosen Minecraft version (or let Wisc download Mojang's runtime automatically)
- **Git** to clone the repository

### Clone the repository

~~~bash
git clone https://github.com/wisc-team/wisc-launcher.git
cd wisc-launcher
~~~

### Install dependencies and start

Use a virtual environment to keep the launcher's dependencies isolated.

**Windows (PowerShell)**

~~~powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

**macOS / Linux**

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py
~~~

### Launch your first Minecraft profile

1. Choose an **Offline username** or sign in with an **Ely.by account**.
2. Select **Latest Release** on Home, or open **Library → New Profile** to pick a Minecraft version and mod loader.
3. Optionally adjust Java, memory, or optimization presets in **Options > Java** (or click **Download Java** to pre-fetch the runtime).
4. Click **Play** to install and launch. Keep an internet connection available for the first launch so game files, libraries, and assets can download.

### Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+1` – `Ctrl+5` | Switch between Home, Library, Mods, Skins, and Options |
| `Ctrl+F` | Focus search |
| `Ctrl+L` | Open the Game Logs window |
| `Enter` | Launch the selected profile |
| `Esc` | Leave a Settings subpage |

## Frequently asked questions

### Does Wisc support Fabric, Forge, NeoForge, and Quilt?

Yes. Choose the loader and a compatible Minecraft version when creating or editing a profile. Open the **Mods** tab to manage installed mods, discover compatible downloads from Modrinth or CurseForge, install **Shaders** and **Texture Packs**, or import **Modpacks** into separate instances. You can also place `.jar` files directly in a profile's `mods` folder via **Open Folder**.

### How do custom Minecraft skins work?

Sign in with an [Ely.by account](https://ely.by/) and refresh your skin in the **Skins** tab—the launcher caches skins locally and bundles a Java skin bridge (`wisc-skin-bridge.jar`) to apply them in-game. **Offline** accounts can upload their own local skin and cape PNGs in **Skins**, which are saved privately per account and never uploaded to external services.

### Can I play Minecraft offline?

Yes, whenever the selected version, mod loader, and required game files are already installed and a compatible Java runtime is available. Installing new versions/content and signing in to Ely.by require an internet connection.

### Where are launcher settings, profiles, and cached skins stored?

Wisc stores its data in a `wisc` folder inside the default Minecraft directory:

| Operating system | Launcher data folder |
| --- | --- |
| Windows | `%APPDATA%\.minecraft\wisc` |
| macOS | `~/Library/Application Support/minecraft/wisc` |
| Linux | `~/.minecraft/wisc` |

Separate game instances live in the Minecraft directory's `instances` folder unless a profile points to an existing game folder. Existing `gr8launcher` data folders and legacy `.data` directories migrate automatically while preserving profiles, artwork, skins, mod records, and native credentials.

## Project structure

```text
Wisc/
├── main.py                 # Launch entry point and updater startup guard
├── wisc/
│   ├── app.py              # PyQt6 window orchestration, navigation, and launch wiring
│   ├── ui/                 # PyQt6 pages, controls, dialogs, 3D skin viewer, and feedback
│   ├── services/           # Minecraft, profiles, accounts, skins, Discord, doctor, and updates
│   ├── mods/               # Modrinth/CurseForge providers, compatibility, installs, modpacks
│   └── core/               # State, storage, native credentials, themes, and paths
├── .assets/                # Minecraft artwork, Pixelify Sans font, icons, skins, and licenses
├── tools/                  # Windows/Linux build scripts, C#/Go updaters, screenshots, skin bridge
├── packaging/              # Windows Inno Setup installer configuration
├── docs/                   # Feature docs, architecture map, screenshots, and release notes
├── temp/                   # Ignored local regression tests and scratch work
└── requirements.txt        # Runtime dependencies (PyQt6, minecraft-launcher-lib, etc.)
```

See the [architecture map](docs/architecture.md) for module details and resource rules. Keep all local test scripts and scratch output in the ignored `temp/` directory; build and release workflows run from a clean checkout without `temp/`.

## Contributing and community

Bug reports, improvements, and documentation contributions are welcome. [Open an issue](https://github.com/wisc-team/wisc-launcher/issues) with your launcher version, OS, Minecraft version, mod loader, and relevant logs, or [submit a pull request](https://github.com/wisc-team/wisc-launcher/pulls).

Join the [launcher community on Discord](https://dsc.gg/_gr8) or visit the [official website](https://wisc.is-a.software).

## License

Wisc is licensed under the [GNU General Public License v3.0](LICENSE).

*Not an official Minecraft product. Not approved by or associated with Mojang or Microsoft.*

---

Made with ❤️ by Jaydeep Patil · Gmail: [jaydeeeepxd@gmail.com](mailto:jaydeeeepxd@gmail.com) · Discord: `@jaydeeppatil23`
