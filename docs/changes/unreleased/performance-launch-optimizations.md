### Added
- Added an **Auto (Max FPS)** optimization preset that probes the target Java runtime and selects compatible Generational ZGC (Java 21+) or tuned G1GC flags, matches `-Xms` to `-Xmx` with safe system RAM headroom, and prevents conflicting user GC/memory flags.
- Added **Process Priority** (`Normal`, `Above Normal`, `High`) with Windows 11 Efficiency Mode (EcoQoS) opt-out for `javaw.exe`.
- Added **Prefer dedicated GPU** in Options > Java & Memory to register `javaw.exe` for High-Performance GPU on Windows hybrid-graphics systems.
- Added **Allow newer Java** in Options > Java & Memory to optionally permit newer compatible Java runtimes (such as Java 21/25 or GraalVM) for older Minecraft versions.

### Changed
- Reduced launch and runtime overhead by skipping `stdout` pipe capture when log recording is disabled and batching log flushes/UI updates when enabled.

### Fixed
- Fixed `load_settings()` not restoring saved `jvm_preset` and `jvm_arguments` values across launcher restarts.
- Prevented JVM startup crashes from incompatible `-XX:+ZGenerational` or unsupported `-XX:+UseShenandoahGC` flags on mismatched Java builds.
