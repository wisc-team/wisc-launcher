### Changed

- Launcher updates across Windows and Linux now use content-defined `.blockmap.json` manifests and HTTP `Range` requests to download only changed blocks when a local baseline package is available, falling back automatically to the full package when needed.
