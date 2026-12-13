# Wisc Launcher — Full UI Revamp Plan

This plan defines the visual and structural revamp of Wisc Launcher's PyQt6 interface (`wisc/ui/`), inspired by the new glassmorphic prototype while keeping the **Home page** layout, element positions, and background artwork essentially unchanged.

---

## 1. Design Direction & Prototype Fixes

The target aesthetic pairs a minimal dark glass window shell with crisp, full-width card rows over a shared version-artwork backdrop.

### Key Visual Principles
- **Shared Atmospheric Backdrop:** The selected profile's artwork remains full-bleed on Home. On all secondary pages (Library, Mods, Skins, Settings), the blurred artwork sits behind the upper header and smoothly fades via a vertical gradient into a deep dark base (`SURFACE`) so content cards stay high-contrast and readable.
- **Unified Window Chrome:** A compact full-width `TitleBar` (`W` logo + `Wisc` on the left; Downloads/Progress, Notifications, Account pill, and Window controls on the right) paired with a slim `SideRail` (Back button at top, primary tabs in the upper-middle, and Settings pinned to the bottom) with a rounded `ChromeJoin` inner corner.
- **Consistent Card & Control Anatomy:** Secondary pages use full-width rounded glass rows (`GlassPanel` / row containers) with:
  - **Left:** `40×40` recessed rounded icon box + outline icon.
  - **Middle:** Primary title, muted single-line subtitle, and optional inline status pills (`ACTIVE`, `RECOMMENDED`, etc.).
  - **Right:** Right-aligned control (`LauncherComboBox`, `ModernSlider` with value label above track, pill toggle switch, or action button).
- **Strict Theme & Appearance Compliance:** Every surface, border, radius, slider, switch, and focus ring must read dynamically from `wisc/ui/theme.py` and the user's Appearance settings (`glass_opacity`, `artwork_blur`, `glass_corners`, `glass_borders`, `ui_style`, and active Minecraft palette).

### Prototype Bugs & Imperfections to Fix
1. **Hardcoded Blue Accent on Sliders/Toggles:** In the prototype, sliders/switches render bright blue even when `Earth 1` (green) is active. Bind all `ModernSlider` fills, toggle switches, and focus indicators to `colors["btn_primary"]`.
2. **Header Action Contrast:** Secondary page header buttons (e.g., `Reset to defaults`) sit over bright artwork areas; give them a consistent dark glass fill and subtle border so contrast stays high over any cover art.
3. **Card Alignment & Spacing:** Standardize row height, vertical centering between left text blocks and right controls, and consistent section spacing (`16px` between sections, `8px` between cards).
4. **Scrollbar & Stray Artifact Polish:** Remove stray floating icons/artifacts near the scroll edge and style the custom scrollbar track/thumb to match the glass border tokens.
5. **Swatches & Dropdowns:** Ensure `Minecraft palettes` shows accurate color swatches inside both the closed `LauncherComboBox` and its popup menu, bounded cleanly to the window.

---

## 2. Homepage Rules (Minimal Changes Only)

**Constraint:** Keep the Home page (`wisc/ui/home.py`) background artwork, element positions, and minimal structure intact.

- **Keep Unchanged:**
  - Full-bleed `ArtworkBackground` with existing vignette/gradient protection.
  - Bottom-left identity block (`64×64` `profile_icon`, `title` + `switch_profile_button`, `details`, and `status` label).
  - Bottom-right `_ActionPill` (`play_button` + `edit_button` + `folder_button` + `logs_button`).
- **Allowed Polish Only:**
  - Sync `_ActionPill`, `switch_profile_button`, and `play_button` corners, border width, and glass opacity with the updated `theme.py` tokens so Home feels cohesive with the new chrome.
  - Tighten text contrast/shadow and hover/press feedback without moving or adding any elements.

---

## 3. Revamp Scope by Area

### Phase 1 — Design Tokens & Shared Controls (`wisc/ui/theme.py`, `wisc/ui/components.py`, `wisc/ui/slider.py`)
- Audit and unify color, radius, border, and opacity tokens in `wisc/ui/theme.py` (including `Glass corners`, `Glass borders`, `Glass opacity`, `Artwork blur`, and `UI style` presets).
- Fix `ModernSlider` (`wisc/ui/slider.py`) and pill switches (`paint_switch` in `components.py`) to use the active theme accent (`colors["btn_primary"]`) instead of static colors.
- Create/standardize a reusable **Setting / Action Row Card** helper in `components.py` (icon box + title + badge pills + subtitle + right control slot) so Settings and list views share identical geometry and hover/focus states.
- Standardize `PageHeader` (title, muted subtitle, right-aligned action buttons) and top-fade backdrop gradient across all secondary pages.

### Phase 2 — Window Shell & Chrome (`wisc/ui/window.py`, `wisc/app.py`, `wisc/ui/progress.py`, `wisc/ui/toasts.py`)
- Refine `TitleBar`:
  - Left: `W` logo + `Wisc` wordmark.
  - Right: Downloads/Progress button, Notification bell button (with badge), compact Account pill (avatar + username), and crisp Minimize / Maximize / Close buttons.
- Refine `SideRail`:
  - Top: Context-aware Back arrow (`<-`).
  - Navigation: Home, Library, Mods, Skins icons with smooth hover/active transitions.
  - Bottom: Settings gear icon with filled theme-accent rounded square when active.
- Update `ChromeJoin` and `ChromeBorderOverlay` so the inner corner between `TitleBar`, `SideRail`, and the page viewport is seamless at all DPI scales and window sizes (`1100×650` minimum and up).
- Align `ProgressHost` and `NotificationSidebar` / `ToastHost` with the updated glass surface and border tokens.

### Phase 3 — Settings / Options Revamp (`wisc/ui/options.py`)
- Rebuild the Settings hub and subpages (**Appearance**, **Java**, **Launcher**, **Account**, **Updates**, **About**) using the new `PageHeader` and unified Setting Row Cards:
  - **Appearance:** Group into `Style and palette` (`Minecraft palettes` with swatches, `UI style`), `Glass and artwork` (`Glass opacity`, `Artwork blur`, `Glass corners`, `Glass borders`), and `Motion and effects` (`Enable animations`, etc.), with `Reset to defaults` in the header.
  - **Java / Launcher / Updates / About:** Convert legacy/mixed controls to the same card-row layout, aligned right controls, and `LauncherComboBox` / `ModernSlider` / pill switches.

### Phase 4 — Library, Mods, & Skins (`wisc/ui/library.py`, `wisc/ui/mods.py`, `wisc/ui/content.py`, `wisc/ui/content_details.py`, `wisc/ui/content_install.py`, `wisc/ui/skins.py`)
- **Library:** Apply the shared `PageHeader`, glass search/filter toolbar, and updated profile card borders/radii/hover states while keeping virtualized card performance.
- **Mods & Modpacks:** Unify the segmented tab bar, search/filter toolbar, `ModList` / content row cards, status badges, and `content_details.py` / `content_install.py` modal/review surfaces with the new glass tokens.
- **Skins:** Align the 3D skin preview panel, account/Ely.by action cards, and pose/model controls with the shared `GlassPanel` and button styling.

### Phase 5 — Dialogs, Onboarding, & Logs (`wisc/ui/profile_dialog.py`, `wisc/ui/account_welcome.py`, `wisc/ui/wisc_account.py`, `wisc/ui/logs.py`)
- Update `profile_dialog.py` (Edit / Create Profile) and account dialogs to use the new glass fields, buttons, and typography.
- Ensure `logs.py` and `updates.py` dialogs match the active theme palette and glass corner/border settings.

---

## 4. Verification Checklist

- **Home Parity:** Verify Home (`wisc/ui/home.py`) preserves its full-bleed background artwork and bottom-bar element positions (ready, downloading, running, empty, and no-profile states).
- **Theme & Settings Matrix:** Test across at least 2 palettes (e.g., `Earth 1` and `Earth 2` / `Redstone`), multiple `Glass opacity` / `Artwork blur` / `Glass corners` / `Glass borders` presets, confirming zero hardcoded blue accents remain.
- **Responsive & DPI:** Check `1100×650` (minimum) and `1366×768+` windows, verifying scrollbars, dropdown bounds, `TitleBar` controls, and `SideRail` alignment.
- **Automated Checks:** Run relevant local `unittest` suites in `wisc-launcher` after each phase.
