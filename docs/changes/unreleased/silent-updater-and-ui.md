### Added

- Added a dedicated Update Ready page with a centered update icon, version summary, **Back** navigation, **Restart now**, and **Later** actions, opening automatically when a background update finishes or at startup if a downloaded update is pending.

### Changed

- Enabled automatic background update downloads by default while keeping the **Download automatically** and **Check automatically** toggles and manual **Check for Updates** button in **Options > About**.
- Updated the Windows updater helper (`updater.exe`) window to match the dark glass Wisc theme.
- Converted the **What's New** and **Launcher Update** views into independent draggable windows.

### Fixed

- Fixed **Check for Updates** rejecting releases after the repository move to `wisc-team/wisc-launcher`.
- Fixed **Options > About** button alignment and release notes dialog initialization.
- Fixed automated README/release preview screenshots capturing the startup intro overlay instead of the Home screen.
