# Wisc UI revamp

The roadmap covers the shared window chrome and the secondary pages. Home serves as a reference for the selected artwork and navigation. Its layout, launch controls, and profile shelf stay as designed.

## Shared window and controls

Strong artwork blur, More opaque glass, and Rounder corners are the defaults. Soft, Strong, and Extra strong apply increasing blur to the selected artwork. The title bar, sidebar, page cards, and toolbar controls sample the same dark glass. Controls inside cards use a quiet fill over the card so the user can see the hit area. Minecraft palettes supply the accent for primary actions and selection.

The title bar and sidebar round into the page at their inside corner. Secondary pages use the same header height and page insets, with page actions aligned to the right. Fields and buttons use consistent hover, press, and keyboard focus feedback.

## Secondary pages

- **Mods and Modpacks** center the two tab groups around a divider. Selected tabs use the palette's contrasting text and icons. Discovery tabs share one result list and action placement. Loading placeholders use the same row height, gaps, icon position, and text rhythm as results. Empty searches and provider errors have dedicated messages.
- **Settings** groups related Appearance, Java, Launcher, and About options. Appearance selectors align in one column. The sidebar houses Back, and section headers house their reset actions.
- **Library and Skins** use the shared headers and controls. Library aligns its filters and count with Mods, and Skins uses the same panel spacing for the preview and account areas.
- **Profile editing and install reviews** share the page typography, glass fields, and action styles. Install reviews keep optional live blur and use scrollable content with the confirm and cancel actions in the footer.

## Checks for future changes

- Compare Mods and Settings over the same bright and dark artwork at 1100×650 and 1366×768, plus a larger window at 150% scaling. Use a flat test backdrop to check exact tint matches across resting controls.
- Check keyboard focus, dropdown positioning, scrolling, and window controls at the minimum size. Exercise first-load placeholders, long titles, empty results, provider errors, and one discovery-to-review flow.
- Resize and switch tabs during transitions, then check that the current page recovers and returning to a result list restores its scroll position. Check image quality at the actual display scale.
- Compare first paint, tab-switch time, and peak memory on Windows using the same window size, display scale, and data. [Performance diagnostics](performance.md)
