### Added

- Added automatic Eclipse Temurin JRE download, SHA-256 verification, and runtime probing fallback when a Minecraft version has no Mojang runtime metadata or Mojang's runtime download fails.

### Fixed

- Fixed `[WinError 2] The system cannot find the file specified` for new users installing modded versions (such as Fabric, Forge, NeoForge, and Quilt) or launching versions without Java on the system `PATH` by resolving and passing a concrete Java executable to mod loader installers and launch commands.
- Added automatic retries with backoff, `Retry-After` handling, bounded timeouts, and partial `Range` resume for Minecraft and mod loader downloads so transient HTTP 429/5xx or dropped connections recover instead of failing launches.
