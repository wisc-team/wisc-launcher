### Changed

- Wisc Client is required only for Wisc Client profiles. Custom and imported profiles no longer inherit the client from global settings.
- FPS Boost starts on for new Wisc Client profiles. Turning it off disables only matching mods it installed. Manually added or changed mods keep their current state. The profile form shows the FPS Boost switch without the explanatory paragraph or inline mod list.
- Removed the global Wisc Client and FPS Boost switches from Settings.

### Fixed

- Wisc Client profiles report an installation error if their required client mod is unavailable, instead of silently launching without it.
