### Fixed

- Cancel active Minecraft, mod loader, Java runtime, and repair downloads immediately instead of waiting for the current file transfer to finish, and clean up partial files on cancellation.
- Prevent the launcher from hanging on background worker threads when closed after cancelling an installation.
