### Added

- Automatic crash classification (`wisc.services.crash`) for graphics/OpenGL/GLX, Java runtime, JVM option, memory, mod/Mixin, and network failures with plain-English explanations on crash.
- One-click redacted diagnostic bundle export (**Export Zip**) and crash summary banner in the Game Logs window.
- Non-interactive pre-launch diagnostics (`wisc.services.doctor`) that repair invalid `entityculling.json` whitelist entries, quarantine 0-byte or corrupted mod JARs before launch, and auto-trigger repair for damaged version files.

### Fixed

- Fixed LZMA-compressed Java runtime downloads failing with `AttributeError` on completion, and reject truncated LZMA streams before saving.
- Isolated the launched Minecraft process from frozen Linux `LD_LIBRARY_PATH` and software-OpenGL environment overrides so system graphics and shell libraries load cleanly.
- Filtered invalid non-option tokens out of custom JVM arguments before launch so stray text cannot be treated as a Java main class.
- Pooled HTTP connections with bounded download concurrency (`MAX_CONCURRENT_DOWNLOADS = 4`) and retry/backoff across Java runtime and mod downloads.
- Detached launched game process groups and isolated per-session `game-*.log` files so closing the launcher does not break game logging pipes.
