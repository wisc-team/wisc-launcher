# Glass Surface Refinement & Left Navigation Rail

### Changed

- Moved navigation from the top title bar pill to a new **left icon rail** (`SideRail`) — 72 px wide, icon-only, with the sliding rounded accent highlight pill gliding vertically behind the active page icon.
- Simplified and slimmed the title bar (42 px tall) to brand logo + "Wisc" wordmark + window controls only — no navigation buttons.
- Positioned the primary navigation icons (Home, Library, Mods, Skins) in the upper-middle of the rail with Settings pinned near the bottom.
- Deepened feature-page backdrop (Mods, Library, Skins, Options) to match the near-black title bar tone, baking a `0.68` dark wash directly into the frosted backdrop composite.
- All glass surfaces are now fully borderless — no white rims, sheen overlays, or 1 px outlines at rest.

### Fixed

- Prevented the title bar's minimize button from receiving keyboard focus highlight when the launcher finishes starting up.
