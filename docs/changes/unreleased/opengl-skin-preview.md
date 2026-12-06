### Added

- Added breathing, weight shifts, glances, and cape movement to the 3D skin preview with separate Options toggles for idle animation and cursor tracking. Cursor tracking is off by default.

### Changed

- Upgraded the 3D skin preview to hardware-accelerated offscreen OpenGL rendering with smooth gliding transitions and drag inertia, keeping the software renderer as an automatic fallback.

### Fixed

- Keep the character’s feet planted and arms clear of the torso, turn the head toward the pointer, and let drag momentum settle after release. Front and Back settle to still inspection views, and Reduce Motion disables automatic movement and gliding.
