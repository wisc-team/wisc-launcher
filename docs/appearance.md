# Launcher themes

Choose a Minecraft theme in **Options > UI > Theme Selection**. Earth 2 is the
default; Redstone, Sculk, Gold, Lush, Amethyst, Cherry Blossom, and Earth 1 are
also available. The choice is saved and applies immediately when the launcher
is idle. Finish active installations or mod operations before switching themes.

The glass opacity choice also darkens the glass surfaces: after Clearer,
Balanced, and More opaque, use Darker for a near-black glass tint.
Artwork blur offers Soft, Medium, Strong, Very strong, and Extra strong stops.

Feature pages use a lighter artwork blur than their glass surfaces. Cards and
rows share the stronger blurred background, while dropdown menus blur the
actual launcher content beneath them and keep their labels sharp. Enable
**Live blur on install reviews** for the same effect behind install dialogs.
Popup captures refresh when the underlying content changes and are released
when hidden; they do not run continuously while the launcher is idle.

The original top navigation, launch controls, and library cards share Wisc's
version artwork and dark glass shell. The fixed title bar uses the supplied
Wisc logo and bundled Clash Display. Page and section headings, profile names,
and prominent labels also use Clash Display throughout the launcher. Small
controls, inputs, and dense details use system fonts; explicitly pixel-styled
text retains Pixelify Sans. Mods, modpacks, notifications, progress, and update
dialogs follow the selected palette, rounded cards, and compact buttons.

Profiles and the Mods profile selector share their artwork, badges, and build
details. Drag a profile by its grip to save its order; use its action menu for
repair, moving, or removal. The editor offers all bundled block/face icons and
custom PNG, JPEG, and WebP images. Custom icons are copied into launcher data so
moving their source image does not lose the selection. Latest Release supports
the same icon choices and extra Java arguments.

To customize a palette from source, edit its entry in `wisc.core.themes.THEMES`:

| Theme token | Controls |
| --- | --- |
| `bg`, `surface`, `card`, `card_hover` | Page and card backgrounds |
| `btn_primary`, `btn_primary_text` | Primary buttons, selection, and progress |
| `text_primary`, `text_secondary`, `text_muted` | Text and icons |
| `border` | Card and input boundaries |

`wisc.ui.theme.apply_legacy_theme` maps these tokens to the retained feature controls.
Colors retain their roles through theme changes, including button styles and
transparent tints; a shared hex value does not conflate background and text.
Error, warning, and loader colors keep their separate meanings. Minecraft art
and skins retain their original colors. Font files and licenses remain bundled
under `.assets/font/` and `.assets/fonts/`.
