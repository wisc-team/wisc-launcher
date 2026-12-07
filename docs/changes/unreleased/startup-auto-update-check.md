### Fixed

- Check GitHub for new launcher releases on every startup (using ETag validation) instead of skipping checks within the 6-hour cache window, so automatic background downloads start without needing a manual check in Settings.
- Retry failed startup update checks automatically after short delays when the network is not ready yet.
