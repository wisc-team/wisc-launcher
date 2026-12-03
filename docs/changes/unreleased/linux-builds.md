### Added

- Added Linux x64 AppImage (`Wisc-<version>-linux-x86_64.AppImage`) and portable `.tar.gz` packaging (`tools/build_linux.py`) with automated GitHub Actions builds on `ubuntu-22.04`.
- Added a standalone Linux update helper (`tools/updater/linux/`) and generalized the update service to support automatic background updates for both AppImage and writable `.tar.gz` installations.

### Fixed

- Updated the Java executable file picker in Options to match `java` on Linux and added POSIX file-locking (`fcntl.flock`) for mod directory operations.
