### Changed

- Give artwork a smooth color glow using a neutral black backdrop gradient and proportional blur. Balance flat glass opacity against the shaded artwork and tighten content row corners so dense pages feel lighter while preserving appearance presets.
- Separate the lighter page blur from the stronger shared glass blur, and blur actual launcher content behind dropdown menus. Install reviews retain their live blur preference. Captures refresh only when needed, use bounded shared storage, and are released when hidden.

### Fixed

- Keep live blur visible and aligned when dropdowns open or close and when install reviews move. Menus inside dialogs blur the dialog underneath, and moving content continues to refresh the capture.
- Load large custom artwork without repeatedly discarding its sharp image while preparing the blurred backgrounds.
