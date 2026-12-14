"""Qt appearance: fonts, colors, radii, painter tokens, and scoped QSS.

Widgets own layout and interaction; keep their appearance values here. The
selectable Minecraft palettes remain shared with the classic frontend.
"""

import sys
from dataclasses import dataclass
from functools import lru_cache

from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from wisc.core.paths import ASSETS_DIR
from wisc.core.themes import DEFAULT_GLASS_PRESETS, DEFAULT_THEME, THEMES, get_theme


SURFACE = "#0B0D0A"
TEXT = "#F1F5EC"
MUTED = "#B1BAAD"
BASE = "#161A14"
ALTERNATE_BASE = "#20251D"
DISABLED_TEXT = "#74806C"
DEFAULT_ACCENT = "#46BA34"
ACTIVE_ACCENT = DEFAULT_ACCENT
ACTIVE_BG = SURFACE
ACTIVE_SURFACE = BASE
ACTIVE_CARD = ALTERNATE_BASE
ACTIVE_BORDER = "#2B3028"
SWITCH_TRACK = "#454C40"
SURFACE_COLORREF = int.from_bytes(bytes.fromhex(SURFACE[1:]), "little")  # Windows 0x00BBGGRR.

PIXEL_FONT_FAMILY = "Pixelify Sans"
DISPLAY_FONT_FAMILY = "Clash Display Variable"
WINDOWS_FONT_FAMILY = "Segoe UI"
FONT_SMALL = 11
FONT_DETAIL = 12
FONT_BODY = 13
FONT_LABEL = 14
FONT_ROW_TITLE = 15
FONT_SUBHEADING = 16
FONT_SHELF_HEADING = 17
FONT_SECTION_HEADING = 18
FONT_DIALOG_TITLE = 20
FONT_PLAYER = 22
FONT_PAGE_TITLE = 24
FONT_ADD_PROFILE = 32
FONT_HERO = 48

RADIUS_SQUARE = 0
RADIUS_FIELD = 8
RADIUS_BUTTON = 8
RADIUS_CARD = 12
RADIUS_PANEL = 14
PILL_RADIUS_RATIO = 0.5
STROKE_FOCUS = 1
STROKE_SELECTION = 2
STROKE_BORDER = 1.25
BORDER_WIDTH = STROKE_BORDER
STROKE_ICON = 1.6
STROKE_CHEVRON = 1.5
ICON_SM = 14
ICON_BTN = 16
ICON_MD = 18
ICON_LG = 24
ICON_XL = 36
ICON_TILE_SIZE = 38
ICON_TILE_RADIUS = 9
BADGE_PILL_HEIGHT = 20

PAGE_MARGINS = (28, 20, 28, 16)
PAGE_SPACING = 16
DIALOG_MARGINS = (24, 20, 24, 20)
DIALOG_SPACING = 12
DIALOG_OUTER_MARGIN = 24
DIALOG_BACKDROP_LIMIT = 800
DIALOG_BLUR_MIN = 12
DIALOG_DIM_ALPHA = 64
DIALOG_OPEN_MS = 160
DIALOG_CLOSE_MS = 120
DIALOG_SLIDE = 12
TOOLBAR_GAP = 8
RESULT_STATUS_HEIGHT = 28
CONTENT_ROW_GAP = 8
CONTENT_TILE_HEIGHT = 96
CONTENT_CARD_HEIGHT = 248
CONTENT_CARD_GAP = 12
CONTENT_BANNER_HEIGHT = 96
HEADER_HEIGHT = 48
FIELD_HEIGHT = 48
PRIMARY_BUTTON_HEIGHT = 44
BUTTON_HEIGHT = 40
SEGMENT_HEIGHT = 36
COMPACT_HEIGHT = 34
PROGRESS_HOST_HEIGHT = 47
LAUNCH_BUTTON_WIDTH = 184
HERO_TITLE_HEIGHT = 64
PROFILE_TILE_WIDTH = 112
PROFILE_TILE_HEIGHT = 150
WINDOW_MIN_WIDTH = 1100
WINDOW_MIN_HEIGHT = 650

GLASS_OPACITY = 0.62
GLASS_TINT_BASE = 0.24
GLASS_TINT_RANGE = 0.60
CONTENT_SURFACE_RADIUS = 9
GLASS_BORDER_ALPHA = 26
GLASS_INSET_BORDER_ALPHA = 28
GLASS_PRIMARY_BORDER_ALPHA = 38
HOME_CONTROL_OPACITY = 0.72
GLASS_INSET_OPACITY = 0.055
GLASS_PRESSED_OPACITY = 0.20
GLASS_HOVER_OPACITY = 0.11
GLASS_FOCUS_OPACITY = 0.08
GLASS_FOCUS_HIGHLIGHT_OPACITY = 0.055
ROW_HOVER_OPACITY = 0.06
DISABLED_CARD_OPACITY = 0.55
ARTWORK_BLUR_RADIUS = 15
ARTWORK_BLUR_LIMIT = 1200
ARTWORK_FROST_WIDTH = 480
ARTWORK_FROST_HEIGHT_RATIO = 0.05
PAGE_BLUR_STRENGTH = 0.50
PAGE_BLUR_LIMIT = 800
LIVE_GLASS_MAX_SIDE = 640
LIVE_GLASS_CACHE_BYTES = 8 * 1024 * 1024
LIVE_GLASS_MOTION_PADDING = 72
LIVE_REVIEW_GLASS_OPACITY = 0.66
FROSTED_BACKDROP_TINT = ((0.0, 128), (0.52, 153), (1.0, 179))
HOME_CHROME_TINT_ALPHA = 90
VIGNETTE_HORIZONTAL = ((0, 199), (0.16, 97), (0.34, 20), (0.50, 0), (0.66, 20), (0.84, 97), (1, 199))
VIGNETTE_VERTICAL = ((0, 158), (0.18, 46), (0.38, 0), (0.54, 0), (0.76, 77), (1, 209))
FEATURE_VIGNETTE_STRENGTH = 0.48
SWITCH_ON_ALPHA = 100
SWITCH_OFF_ALPHA = 180
SWITCH_DISABLED_ALPHA = 65
SWITCH_DISABLED_THUMB_ALPHA = 105
SLIDER_INSET = 16
SLIDER_TRACK_HEIGHT = 8
SLIDER_TRACK_ALPHA = (44, 26)
SLIDER_MIN_TICK_SPACING = 14
SLIDER_TICK_RADIUS = 1.5
SLIDER_TICK_ALPHA = 152
SLIDER_THUMB_SIZE = (17.0, 20.0)
SLIDER_THUMB_RADIUS = 6.0
SLIDER_THUMB_GROWTH = 2.0
SLIDER_SHADOW_ALPHA = 170
SLIDER_GRIP_SIZE = (1.5, 7.0)
SLIDER_GRIP_ALPHA = 125
SLIDER_HALO_RADIUS = 16.0
SLIDER_HALO_ALPHA = 112
SLIDER_VALUE_MS = 155
SLIDER_SNAP_MS = 95
SLIDER_FEEDBACK_MS = 135
DROPDOWN_HOVER_ALPHA = 38
CARD_CAPTION_ALPHA = 100
CARD_SHADE_TOP_ALPHA = 0
CARD_SHADE_BOTTOM_ALPHA = 160
WINDOW_PRESSED_ALPHA = 36
WINDOW_HOVER_ALPHA = 20

_GLASS_OPACITY_OFFSETS = {
    "Clearer": -0.12,
    "Balanced": 0.0,
    "More opaque": 0.17,
    "Darker": 0.28,
}
_ARTWORK_BLUR_RADII = {"Soft": 5, "Medium": 10, "Strong": ARTWORK_BLUR_RADIUS,
                       "Very strong": 30, "Extra strong": 45}
_GLASS_CORNER_SCALES = {"Compact": 0.72, "Rounded": 1.0, "Rounder": 1.32}
_GLASS_BORDER_WIDTHS = {"Off": 0.0, "Thin": 1.0, "Medium": 1.25, "Thick": 1.65}
CORNER_SCALE = _GLASS_CORNER_SCALES[DEFAULT_GLASS_PRESETS["glass_corners"]]


def set_active_accent(accent: str) -> None:
    """Update the active theme accent color used by painted controls."""
    global ACTIVE_ACCENT
    if accent:
        ACTIVE_ACCENT = str(accent)


def set_active_theme(colors: dict[str, str]) -> None:
    """Update active theme surface, background, border, and accent tokens."""
    global ACTIVE_BG, ACTIVE_SURFACE, ACTIVE_CARD, ACTIVE_BORDER
    set_active_accent(colors.get("btn_primary", DEFAULT_ACCENT))
    if colors.get("bg"):
        ACTIVE_BG = str(colors["bg"])
    if colors.get("surface"):
        ACTIVE_SURFACE = str(colors["surface"])
    if colors.get("card"):
        ACTIVE_CARD = str(colors["card"])
    if colors.get("border"):
        ACTIVE_BORDER = str(colors["border"])


def accent_color() -> QColor:
    """Return the active theme accent as a QColor."""
    return QColor(ACTIVE_ACCENT)


def set_border_width(width: float) -> None:
    """Update the active border width used by painted controls and QSS."""
    global BORDER_WIDTH
    BORDER_WIDTH = max(0.0, float(width))


def set_corner_scale(scale: float) -> None:
    """Update the active corner scale used by painted controls and QSS."""
    global CORNER_SCALE
    CORNER_SCALE = max(0.0, float(scale))


def scaled_radius(
    radius: float | tuple[float, float, float, float],
    corner_scale: float | None = None,
) -> float | tuple[float, float, float, float]:
    """Scale a corner radius or 4-corner tuple by the active corner preset."""
    scale = CORNER_SCALE if corner_scale is None else corner_scale
    if isinstance(radius, tuple):
        return tuple(value * scale for value in radius)
    return radius * scale


@dataclass(frozen=True)
class GlassAppearance:
    opacity_offset: float = _GLASS_OPACITY_OFFSETS[DEFAULT_GLASS_PRESETS["glass_opacity"]]
    blur_radius: int = _ARTWORK_BLUR_RADII[DEFAULT_GLASS_PRESETS["artwork_blur"]]
    corner_scale: float = _GLASS_CORNER_SCALES[DEFAULT_GLASS_PRESETS["glass_corners"]]
    border_width: float = _GLASS_BORDER_WIDTHS[DEFAULT_GLASS_PRESETS["glass_border"]]
    reduce_motion: bool = False
    live_review_glass: bool = False

    @classmethod
    def from_settings(cls, settings: dict[str, object]) -> "GlassAppearance":
        return cls(
            opacity_offset=_GLASS_OPACITY_OFFSETS.get(str(settings.get("glass_opacity")), cls.opacity_offset),
            blur_radius=_ARTWORK_BLUR_RADII.get(str(settings.get("artwork_blur")), cls.blur_radius),
            corner_scale=_GLASS_CORNER_SCALES.get(str(settings.get("glass_corners")), cls.corner_scale),
            border_width=_GLASS_BORDER_WIDTHS.get(str(settings.get("glass_border")), cls.border_width),
            reduce_motion=settings.get("reduce_motion") is True,
            live_review_glass=settings.get("live_review_glass") is True,
        )

    def radius(self, radius: float | tuple[float, float, float, float]):
        if isinstance(radius, tuple):
            return tuple(value * self.corner_scale for value in radius)
        return radius * self.corner_scale

    def opacity(self, opacity: float) -> float:
        return min(1.0, max(0.0, opacity + self.opacity_offset))


DEFAULT_APPEARANCE = GlassAppearance()

# Preserve local stylesheet scope rather than changing Qt's inheritance rules.
DIVIDER_STYLESHEET = "background: rgba(255, 255, 255, 18); border: none;"
TAB_DIVIDER_STYLESHEET = "background: rgba(241, 245, 236, 102); border: none;"
ACCOUNT_BADGE_STYLESHEET = (
    f"background: rgba(255, 255, 255, 16); border: 1px solid rgba(255, 255, 255, {GLASS_BORDER_ALPHA}); "
    f"border-radius: {RADIUS_FIELD}px; padding: 3px 9px;"
)
AVATAR_STYLESHEET = (
    f"background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, {GLASS_BORDER_ALPHA}); "
    f"border-radius: {RADIUS_BUTTON}px;"
)
DROPDOWN_STYLESHEET = """
            QListView, QListView > QWidget, QListView::item { background: transparent; border: 0; padding: 0; outline: 0; }
            QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0; }
            QScrollBar::handle:vertical { background: rgba(241, 245, 236, 65); border-radius: 3px; min-height: 24px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
        """


def with_alpha(color: str | QColor, alpha: int) -> QColor:
    """Copy a theme color with an 8-bit alpha for painter fills."""
    result = QColor(color)
    result.setAlpha(alpha)
    return result


def glass_border_color(alpha: int = GLASS_BORDER_ALPHA) -> QColor:
    """Subtle light border for glass surfaces and controls."""
    return QColor(255, 255, 255, alpha)


class FocusCues(QObject):
    """Show button focus for keyboard navigation without outlining mouse clicks."""

    def __init__(self, application: QApplication):
        super().__init__(application)
        self._application = application
        self._keyboard = False

    def _set_cue(self, widget: QWidget | None, visible: bool) -> None:
        if widget is None or bool(widget.property("keyboardFocus")) == visible:
            return
        widget.setProperty("keyboardFocus", visible)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    def pointer_input(self) -> None:
        self._keyboard = False
        self._set_cue(self._application.focusWidget(), False)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            self.pointer_input()
        elif kind == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Tab, Qt.Key.Key_Backtab, Qt.Key.Key_Left, Qt.Key.Key_Right,
            Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
        ):
            self._keyboard = True
            self._set_cue(self._application.focusWidget(), True)
        elif isinstance(watched, QWidget) and kind == QEvent.Type.FocusIn:
            keyboard = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                           Qt.FocusReason.ShortcutFocusReason)
            self._keyboard = keyboard or self._keyboard
            self._set_cue(watched, self._keyboard and event.reason() != Qt.FocusReason.MouseFocusReason)
        elif isinstance(watched, QWidget) and kind == QEvent.Type.FocusOut:
            self._set_cue(watched, False)
        return False


def install_focus_cues() -> FocusCues:
    application = QApplication.instance()
    cues = getattr(application, "_wisc_focus_cues", None)
    if cues is None:
        cues = FocusCues(application)
        application._wisc_focus_cues = cues
        application.installEventFilter(cues)
    return cues


def ui_font(size: int, *, bold: bool = False, pixel: bool = False, family: str | None = None) -> QFont:
    """Use Clash Display for titles and prominent labels, system type for details."""
    return QFont(_font_template(QApplication.font().toString(), size, bold, pixel, family))


@lru_cache(maxsize=64)
def _font_template(base: str, size: int, bold: bool, pixel: bool, family: str | None) -> QFont:
    target_family = PIXEL_FONT_FAMILY if pixel else family
    if target_family is None and (size >= FONT_ROW_TITLE or (bold and size >= FONT_BODY)):
        target_family = DISPLAY_FONT_FAMILY
    font = QFont(target_family) if target_family else QFont()
    if not target_family:
        font.fromString(base)
    font.setPixelSize(size)
    if target_family == DISPLAY_FONT_FAMILY:
        font.setWeight(QFont.Weight.Normal)
        font.setVariableAxis(font.Tag(b"wght"), 600.0 if bold else 400.0)
    else:
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


def display_brand_font(size: int = 18) -> QFont:
    """Clash Display Medium font used for Wisc branding and Play CTA."""
    font = ui_font(size, family=DISPLAY_FONT_FAMILY)
    font.setWeight(QFont.Weight.Normal)
    font.setVariableAxis(font.Tag(b"wght"), 500.0)
    return font


def install_fonts() -> None:
    QFontDatabase.addApplicationFont(str(ASSETS_DIR / "fonts" / "PixelifySans.ttf"))
    QFontDatabase.addApplicationFont(str(ASSETS_DIR / "fonts" / "ClashDisplay-Variable.ttf"))
    QFontDatabase.addApplicationFont(str(ASSETS_DIR / "fonts" / "Outfit-Variable.ttf"))
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    if sys.platform == "win32":
        font.setFamily(WINDOWS_FONT_FAMILY)
    font.setPixelSize(FONT_BODY)
    QApplication.setFont(font)


def dark_palette(colors: dict[str, str]) -> QPalette:
    set_active_theme(colors)
    palette = QPalette()
    for role, value in {
        QPalette.ColorRole.Window: SURFACE,
        QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Base: BASE,
        QPalette.ColorRole.AlternateBase: ALTERNATE_BASE,
        QPalette.ColorRole.Text: TEXT,
        QPalette.ColorRole.Button: ALTERNATE_BASE,
        QPalette.ColorRole.ButtonText: TEXT,
        QPalette.ColorRole.ToolTipBase: ALTERNATE_BASE,
        QPalette.ColorRole.ToolTipText: TEXT,
        QPalette.ColorRole.Highlight: colors["btn_primary"],
        QPalette.ColorRole.HighlightedText: colors["btn_primary_text"],
        QPalette.ColorRole.Link: colors["btn_primary"],
        QPalette.ColorRole.LinkVisited: colors["btn_primary_hover"],
        QPalette.ColorRole.PlaceholderText: MUTED,
    }.items():
        palette.setColor(role, QColor(value))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(DISABLED_TEXT))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(DISABLED_TEXT))
    return palette


def stylesheet(
    colors: dict[str, str],
    *,
    border_width: float | None = None,
    corner_scale: float | None = None,
) -> str:
    accent = colors["btn_primary"]
    set_active_theme(colors)
    selection = QColor(accent)
    selection_fill = f"rgba({selection.red()}, {selection.green()}, {selection.blue()}, 46)"
    width = BORDER_WIDTH if border_width is None else max(0.0, float(border_width))
    scale = CORNER_SCALE if corner_scale is None else max(0.0, float(corner_scale))
    r_field = round(RADIUS_FIELD * scale, 2)
    r_button = round(RADIUS_BUTTON * scale, 2)
    r_card = round(RADIUS_CARD * scale, 2)
    r_tabs = round(11 * scale, 2)
    border_rule = f"{width:g}px solid rgba(255, 255, 255, {GLASS_BORDER_ALPHA})" if width > 0 else "0"
    primary_border_rule = f"{width:g}px solid rgba(255, 255, 255, {GLASS_PRIMARY_BORDER_ALPHA})" if width > 0 else "0"
    return f"""
        QWidget {{ color: {TEXT}; }}
        QWidget#tabs {{ background: rgba(255, 255, 255, 4); border-radius: {r_tabs:g}px; }}
        QLabel {{ background: transparent; }}
        QLabel[muted="true"] {{ color: {MUTED}; }}
        QLabel[friendSelected="true"] {{ color: {colors['btn_primary_text']}; }}
        QLabel[friendSelected="false"][available="true"] {{ color: {accent}; }}
        QLabel#accountBadge {{
            background: rgba(255, 255, 255, 16);
            border: {border_rule};
            border-radius: {r_field:g}px;
            padding: 3px 9px;
        }}
        QLabel#skinAvatar {{
            background: rgba(255, 255, 255, 10);
            border: {border_rule};
            border-radius: {r_button:g}px;
        }}
        QPushButton, QToolButton {{
            background: {SURFACE}; border: {border_rule}; border-radius: {r_button:g}px;
            padding: 8px 14px; font-weight: 600;
        }}
        QPushButton:hover, QToolButton:hover {{ background: #161815; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {SURFACE}; }}
        QPushButton[glass="true"], QPushButton[glass="true"]:hover,
        QPushButton[glass="true"]:pressed, QPushButton[glass="true"]:disabled,
        QPushButton[glass="true"][primary="true"], QPushButton[glass="true"][primary="true"]:hover,
        QPushButton[glass="true"][primary="true"]:pressed, QPushButton[glass="true"][primary="true"]:disabled,
        QPushButton[glass="true"]:checked, QPushButton[glass="true"]:checked:hover,
        QPushButton[glass="true"]:checked:pressed, QPushButton[glass="true"]:checked:disabled {{ background: transparent; border: 0; }}
        QPushButton[keyboardFocus="true"]:focus, QToolButton[keyboardFocus="true"]:focus {{
            border: 0;
        }}
        QPushButton:disabled {{ color: {DISABLED_TEXT}; background: {SURFACE}; }}
        QPushButton[glass="true"]:disabled, QPushButton[glass="true"][primary="true"]:disabled,
        QPushButton[glass="true"]:checked:disabled {{ color: {DISABLED_TEXT}; background: transparent; }}
        QPushButton#launch, QPushButton[primary="true"] {{
            background: {accent}; color: {colors['btn_primary_text']};
            border: {primary_border_rule};
            padding: 6px 22px 10px 22px;
        }}
        QPushButton[glass="true"][primary="true"], QPushButton[glass="true"]:checked {{
            background: transparent; border: 0; color: {colors['btn_primary_text']};
            padding: 6px 14px 10px 14px;
        }}
        QPushButton[glass="true"][primary="true"]:pressed, QPushButton[glass="true"]:checked:pressed,
        QPushButton[glass="true"][primary="true"]:disabled, QPushButton[glass="true"]:checked:disabled {{
            padding: 8px 14px;
        }}
        QPushButton#launch, QPushButton[primary="true"] {{
            padding: 6px 22px 10px 22px;
        }}
        QPushButton#launch[keyboardFocus="true"]:focus:!pressed:enabled,
        QPushButton[primary="true"][keyboardFocus="true"]:focus:!pressed:enabled,
        QPushButton#launch:hover, QPushButton[primary="true"]:hover {{ background: {colors['btn_primary_hover']}; }}
        QPushButton#launch:pressed, QPushButton[primary="true"]:pressed {{ background: {colors['btn_primary_active']}; }}
        QPushButton#launch:disabled, QPushButton[primary="true"]:disabled {{ background: {SURFACE}; color: {DISABLED_TEXT}; }}
        QPushButton#launch[glass="true"], QPushButton#launch[glass="true"]:hover,
        QPushButton#launch[glass="true"]:pressed, QPushButton#launch[glass="true"]:disabled {{
            background: transparent; border: 0;
        }}
        QPushButton#launch[glass="true"]:disabled {{ color: {DISABLED_TEXT}; }}
        QPushButton#nav {{ background: transparent; border: 0; color: {MUTED}; padding: 0; }}
        QPushButton#nav:hover {{ background: transparent; color: {TEXT}; }}
        QPushButton#nav:checked {{ background: transparent; color: {accent}; }}
        QPushButton#tab {{ background: transparent; border: 0; color: {MUTED}; padding: 6px 11px; border-radius: {r_button:g}px; }}
        QPushButton#tab[keyboardFocus="true"]:focus {{ background: rgba(255, 255, 255, 18); color: {TEXT}; }}
        QPushButton#tab:checked {{ background: {selection_fill}; color: #FFFFFF; }}
        QPushButton#tab[sliding="true"] {{
            padding: 4px 11px 8px 11px;
        }}
        QPushButton#tab[sliding="true"]:checked {{
            background: transparent; color: {colors['btn_primary_text']};
        }}
        QPushButton#tab[sliding="true"]:checked[keyboardFocus="true"]:focus {{
            background: rgba(255, 255, 255, 18); color: {colors['btn_primary_text']};
        }}
        QPushButton#quiet {{ background: transparent; border: 0; color: {MUTED}; padding: 6px 10px; }}
        QPushButton#quiet:hover {{ background: rgba(255, 255, 255, 10); color: {TEXT}; }}
        QPushButton#newProfile {{ background: transparent; border: 0; border-radius: {r_card:g}px; padding: 12px; }}
        QPushButton#newProfile:hover {{ background: transparent; }}
        QComboBox {{ background: transparent; border: 0; }}
        QLineEdit {{ background: transparent; border: 0; border-radius: {r_field:g}px; padding: 8px 14px; }}
        QScrollArea#friendsScroll, QWidget#friendsContent, QTextBrowser#friendsHistory,
        QScrollArea#libraryScroll, QWidget#libraryContent,
        QScrollArea#skinsScroll, QWidget#skinsContent,
        QScrollArea#optionsScroll, QWidget#optionsContent,
        QScrollArea#contentScroll, QWidget#contentScrollBody,
        QListView#contentList, QTextBrowser#contentMarkdown {{ background: transparent; border: 0; }}
        QListView#contentList::item {{ background: transparent; border: 0; }}
        QDialog#contentReview {{ background: {SURFACE}; }}
        QCheckBox {{ background: transparent; spacing: 8px; }}
        QCheckBox::indicator {{ width: 16px; height: 16px; }}
        QScrollBar:vertical {{
            background: transparent; width: 6px; margin: 4px 0; border-radius: 3px;
        }}
        QScrollBar::handle:vertical {{
            background: rgba(241, 245, 236, 68); min-height: 28px; border-radius: 3px;
        }}
        QScrollBar::handle:vertical:hover {{ background: rgba(241, 245, 236, 128); }}
        QLabel#badgePill {{
            background: rgba(255, 255, 255, 14);
            border: {border_rule};
            border-radius: {round(6 * scale, 2):g}px;
            color: {MUTED};
            padding: 1px 7px;
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.4px;
        }}
        QLabel#badgePill[active="true"] {{
            background: {selection_fill};
            border: 1px solid rgba({selection.red()}, {selection.green()}, {selection.blue()}, 120);
            color: {TEXT};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QToolButton#cardActions {{
            background: rgba(11, 13, 10, 170);
            border: {border_rule};
            padding: 0;
            border-radius: {r_field:g}px;
        }}
        QToolButton#cardActions::menu-indicator {{ image: none; }}
        QMenu {{ background: transparent; border: 0; padding: 6px; }}
        QMenu::item {{ padding: 7px 14px; border-radius: {r_field:g}px; }}
        QMenu::icon {{ padding-left: 8px; }}
        QMenu::item:selected {{ background: {selection_fill}; }}
        QProgressBar {{
            background: rgba(255, 255, 255, 12);
            border: {border_rule};
            border-radius: {round(6 * scale, 2):g}px;
            color: {TEXT};
            text-align: center;
        }}
        QProgressBar::chunk {{ background: {accent}; border-radius: {round(6 * scale, 2):g}px; }}
        QProgressBar[thin="true"] {{ border: 0; border-radius: 3px; }}
        QProgressBar[thin="true"]::chunk {{ border-radius: 3px; }}
        QSlider#modernSlider {{ background: transparent; border: none; }}
        QLabel[progressStatus="true"] {{ color: {MUTED}; }}
        QToolTip {{ background: #171C14; color: {TEXT}; border: {border_rule}; padding: 8px; }}
    """
