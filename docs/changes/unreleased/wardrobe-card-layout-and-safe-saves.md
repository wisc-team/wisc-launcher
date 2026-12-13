### Fixed

- The cloud panel has a centered Wardrobe heading in Clash Display instead of repeating the Wisc badge. Perspective, front-facing player, and back-facing player icons now identify the preview views.
- Removed the repeated avatar, username, and skin-status row from the Wisc wardrobe to give the collections more room.
- Saved skins and the single add tile now share responsive card widths that fill the wardrobe. Removed nested card backgrounds, restored visible menu icons, and kept equipped skins marked with a small checkmark.
- Equipped skins and capes highlight the inner model area with the theme accent, keeping names and menu footers neutral. Card borders follow the appearance setting.
- The transparent player preview stays vertically centered beside a full-height wardrobe. Only the wardrobe contents scroll, keeping the preview and account controls in place.
- The wardrobe scrollbar has a reserved gutter, separating it from cards and counters without shifting the grid when scrolling becomes necessary.
- Fixed card overlap and clipping when resizing or scrolling, kept the preview stable, and moved refresh into the account header. Unchanged cards retain their widgets during refresh.
- Wardrobe uploads use a dedicated save endpoint so older servers cannot mistake adding a saved skin for replacing the current one. Incompatible servers show an update message without changing saved skins.
