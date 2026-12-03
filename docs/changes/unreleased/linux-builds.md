### Added

- Added Linux x64 portable `.tar.gz` packaging (`tools/build_linux.py`) and automated GitHub Actions builds on `ubuntu-22.04`.
- Added a standalone Linux update helper (`tools/updater/linux/`) and generalized the update service to support `.tar.gz` self-updates on writable Linux installations.

### Fixed

- Updated the Java executable file picker in Options to match `java` on Linux and added POSIX file-locking (`fcntl.flock`) for mod directory operations.
