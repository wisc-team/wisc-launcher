### Added

- Added the Wisc Client foundation for compatible Fabric profiles, including companion mod staging, pre-launch config sync, and an authenticated localhost launcher bridge.
- Added **FPS Boost** for Wisc Client profiles to install compatible performance mods (Sodium, Lithium, ImmediatelyFast, Entity Culling, FerriteCore, and ModernFix) while avoiding conflicts with existing renderers.
- Added **Wisc Client** and **FPS Boost** indicators to profile details on Home, Library, and the Mods profile selector.

### Fixed

- Fixed **FPS Boost** failing to install performance mods when profile loaders used title case (such as `Fabric`), and ensured **Fabric API** is installed for Wisc Client Fabric/Quilt profiles so HUD and keybind hooks load in-game.
