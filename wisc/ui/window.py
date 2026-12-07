"""Cross-platform Wisc title bar and left icon rail with isolated native Windows enhancements."""

from __future__ import annotations

from pathlib import Path
import sys
from math import ceil
from typing import TYPE_CHECKING

from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme as theme
from wisc.ui.components import (
    ElidedLabel, GlassButton, GlassPanel, artwork_image, asset_icon, draw_edge_glow, paint_glass,
    paint_glass_control, reduced_motion, text_label,
)
from wisc.ui.geometry import WindowGeometry
from wisc.ui.icons import ui_pixmap
from wisc.ui.progress import ProgressViewerButton
from wisc.ui.theme import MUTED, TEXT, install_focus_cues, ui_font

if TYPE_CHECKING:
    from wisc.ui.native import NativeWindow


TITLE_BAR_HEIGHT = 52
SIDE_RAIL_WIDTH = 72
SIDE_RAIL_ICON_SIZE = 24
SIDE_RAIL_BTN_W = 54
SIDE_RAIL_BTN_H = 48
SIDE_RAIL_BTN_SPACING = 8


def navigation_icon(page: str, color: str) -> QIcon:
    names = {"home": "home.svg", "installations": "library.svg", "mods": "mods.svg",
             "skins": "skins.svg", "options": "settings.svg"}
    return asset_icon(ASSETS_DIR / "tab-icons" / names.get(page, "settings.svg"), color)


class WindowButton(QAbstractButton):
    def __init__(self, action: str, window: QMainWindow):
        super().__init__()
        self.action, self._window = action, window
        self._accent = theme.DEFAULT_ACCENT
        self.native_hover = False
        self.setFixedSize(36, 36)
        self.setToolTip(action.capitalize())
        self.setAccessibleName(action.capitalize())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: window.request_window_action(self.action))

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.native_hover or self.underMouse() or self.isDown():
            tint = QColor(self._accent) if self.action == "close" else QColor(TEXT)
            tint.setAlpha(theme.WINDOW_PRESSED_ALPHA if self.isDown() else theme.WINDOW_HOVER_ALPHA)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            btn_radius = theme.scaled_radius(theme.RADIUS_BUTTON)
            painter.drawRoundedRect(QRectF(self.rect()), btn_radius, btn_radius)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(self._accent if self.action == "close" else TEXT), theme.STROKE_ICON))
        if self.action == "minimize":
            painter.drawLine(13, 18, 23, 18)
        elif self.action == "close":
            painter.drawLine(13, 13, 23, 23)
            painter.drawLine(23, 13, 13, 23)
        elif self._window.window_maximized:
            rear = QPainterPath()
            rear.moveTo(15, 14)
            rear.lineTo(15, 12)
            rear.lineTo(24, 12)
            rear.lineTo(24, 21)
            rear.lineTo(22, 21)
            painter.drawPath(rear)
            painter.drawRect(QRectF(12, 15, 9, 9))
        else:
            painter.drawRect(QRectF(13, 13, 10, 10))


class _NavTabButton(QPushButton):
    """Side-rail navigation button with hover fade and smooth icon tint crossfade."""

    def __init__(self, page: str, label: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._page = page
        self._accent = theme.DEFAULT_ACCENT
        self._hover_progress = 0.0
        self._active_progress = 0.0
        self._badge = False
        self._pixmaps: dict[tuple[str, float], QPixmap] = {}

        self.setObjectName("nav")
        self.setFixedSize(SIDE_RAIL_BTN_W, SIDE_RAIL_BTN_H)
        self.setIconSize(QSize(SIDE_RAIL_ICON_SIZE, SIDE_RAIL_ICON_SIZE))
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_step)

        self._active_anim = QVariantAnimation(self)
        self._active_anim.setDuration(220)
        self._active_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._active_anim.valueChanged.connect(self._on_active_step)

    def _on_hover_step(self, value: object) -> None:
        self._hover_progress = float(value)
        self.update()

    def _on_active_step(self, value: object) -> None:
        self._active_progress = float(value)
        self.update()

    def set_accent(self, accent: str) -> None:
        if self._accent != accent:
            self._accent = accent
            self._pixmaps.clear()
            self.update()

    def set_badge(self, active: bool) -> None:
        active = bool(active)
        if self._badge != active:
            self._badge = active
            self.update()

    def set_active(self, active: bool, *, animate: bool = True) -> None:
        self.setChecked(active)
        target = 1.0 if active else 0.0
        if not animate or not self.isVisible():
            self._active_anim.stop()
            self._active_progress = target
            self.update()
            return
        if abs(target - self._active_progress) < 0.01 and self._active_anim.state() != QAbstractAnimation.State.Running:
            return
        self._active_anim.stop()
        self._active_anim.setStartValue(self._active_progress)
        self._active_anim.setEndValue(target)
        self._active_anim.start()

    def _pixmap_for(self, color: str, dpr: float) -> QPixmap:
        key = (color, dpr)
        cached = self._pixmaps.get(key)
        if cached is not None:
            return cached
        pixmap = navigation_icon(self._page, color).pixmap(self.iconSize())
        self._pixmaps[key] = pixmap
        return pixmap

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        focus_active = self.hasFocus() and bool(self.property("keyboardFocus"))
        if self._hover_progress > 0.005 or focus_active:
            alpha = max(round(14 * self._hover_progress), 14 if focus_active else 0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, alpha))
            btn_radius = theme.scaled_radius(theme.RADIUS_BUTTON)
            painter.drawRoundedRect(QRectF(self.rect()), btn_radius, btn_radius)

        dpr = self.devicePixelRatioF()
        muted_px = self._pixmap_for(MUTED, dpr)
        accent_px = self._pixmap_for(self._accent, dpr)
        size = self.iconSize()
        target_rect = QRectF(
            (self.width() - size.width()) / 2.0,
            (self.height() - size.height()) / 2.0,
            size.width(),
            size.height(),
        )

        if self._active_progress < 0.995:
            painter.setOpacity(1.0 - self._active_progress)
            painter.drawPixmap(target_rect, muted_px, QRectF(muted_px.rect()))
        if self._active_progress > 0.005:
            painter.setOpacity(self._active_progress)
            painter.drawPixmap(target_rect, accent_px, QRectF(accent_px.rect()))
        if self._badge:
            painter.setOpacity(1.0)
            dot_r = 4.0
            cx = target_rect.right() - 1.0
            cy = target_rect.top() + 1.0
            painter.setPen(QPen(QColor(18, 20, 26, 220), 1.5))
            painter.setBrush(QColor(self._accent))
            painter.drawEllipse(QPointF(cx, cy), dot_r, dot_r)


class _SideRailBackButton(QPushButton):
    """Unselectable side-rail back button matching _NavTabButton styling without active highlight."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hover_progress = 0.0
        self.setObjectName("navBack")
        self.setFixedSize(SIDE_RAIL_BTN_W, SIDE_RAIL_BTN_H)
        self.setToolTip("Back")
        self.setAccessibleName("Back")
        self.setCheckable(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        sp = self.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        self.setSizePolicy(sp)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_step)

    def _on_hover_step(self, value: object) -> None:
        self._hover_progress = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        focus_active = self.hasFocus() and bool(self.property("keyboardFocus"))
        if self._hover_progress > 0.005 or focus_active:
            alpha = max(round(14 * self._hover_progress), 14 if focus_active else 0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, alpha))
            btn_radius = theme.scaled_radius(theme.RADIUS_BUTTON)
            painter.drawRoundedRect(QRectF(self.rect()), btn_radius, btn_radius)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        pen = QPen(QColor(MUTED), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(cx + 6.0, cy)
        path.lineTo(cx - 6.0, cy)
        path.moveTo(cx - 1.0, cy - 5.0)
        path.lineTo(cx - 6.0, cy)
        path.lineTo(cx - 1.0, cy + 5.0)
        painter.drawPath(path)


class ChromeJoin(QWidget):
    """Fill the inside corner where the two bars meet the page."""

    def __init__(self, parent: QWidget, appearance: theme.GlassAppearance):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.apply_appearance(appearance)

    def apply_appearance(self, appearance: theme.GlassAppearance) -> None:
        self._radius = appearance.radius(theme.RADIUS_CARD)
        size = ceil(self._radius)
        self.setFixedSize(size, size)
        self.update()

    def paintEvent(self, event) -> None:
        radius = self._radius
        corner = QPainterPath()
        corner.moveTo(0, 0)
        corner.lineTo(radius, 0)
        corner.arcTo(QRectF(0, 0, radius * 2, radius * 2), 90, 90)
        corner.closeSubpath()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipPath(corner)
        paint_glass(self, painter, radius=0, border=False)


class ChromeBorderOverlay(QWidget):
    """Single continuous inner-edge border across TitleBar, ChromeJoin, and SideRail."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        width = theme.BORDER_WIDTH
        if width <= 0.0 or self.width() <= SIDE_RAIL_WIDTH or self.height() <= TITLE_BAR_HEIGHT:
            return
        inset = width * 0.5
        radius = float(theme.scaled_radius(theme.RADIUS_CARD))
        path = QPainterPath()
        top_y = float(TITLE_BAR_HEIGHT) - inset
        left_x = float(SIDE_RAIL_WIDTH) - inset
        path.moveTo(float(self.width()), top_y)
        path.lineTo(float(SIDE_RAIL_WIDTH) + radius, top_y)
        if radius > 0.0:
            arc_diam = (radius + inset) * 2.0
            path.arcTo(QRectF(left_x, top_y, arc_diam, arc_diam), 90.0, 90.0)
        else:
            path.lineTo(left_x, top_y)
        path.lineTo(left_x, float(self.height()))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(theme.glass_border_color(), width))
        painter.drawPath(path)


class SideRail(GlassPanel):
    """Left icon rail: nav buttons stacked vertically with sliding highlight pill, settings pinned at bottom."""

    navigation_requested = pyqtSignal(str)
    back_requested = pyqtSignal()

    # Pages shown in top group (order matters)
    NAV_PAGES = [
        ("home", "Home"),
        ("installations", "Library"),
        ("mods", "Mods & Modpacks"),
        ("skins", "Skins"),
    ]
    BOTTOM_PAGES = [
        ("options", "Options"),
    ]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, radius=theme.RADIUS_SQUARE, border=False)
        self.setFixedWidth(SIDE_RAIL_WIDTH)

        self._accent = theme.DEFAULT_ACCENT
        self._page = "home"
        self._icon_colors: dict[str, str] = {}
        self._active_button: _NavTabButton | None = None

        # Sliding highlight pill Y position
        self._pill_y = 0.0
        self._pill_height = float(SIDE_RAIL_BTN_H)
        self._pill_initialized = False
        self._pill_anim = QVariantAnimation(self)
        self._pill_anim.setDuration(220)
        self._pill_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pill_anim.valueChanged.connect(self._on_pill_step)

        # Layout: upper-middle nav group matching reference placement, settings pinned near bottom
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 12, 0, 16)
        layout.setSpacing(SIDE_RAIL_BTN_SPACING)

        self.buttons: dict[str, _NavTabButton] = {}
        self.back_button = _SideRailBackButton(self)
        self.back_button.clicked.connect(self.back_requested.emit)
        self.back_button.setVisible(False)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignHCenter)

        layout.addStretch(1)

        for page, label in self.NAV_PAGES:
            btn = _NavTabButton(page, label, self)
            btn.clicked.connect(lambda checked=False, k=page: self._request_navigation(k))
            self.buttons[page] = btn
            layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)

        layout.addStretch(2)

        for page, label in self.BOTTOM_PAGES:
            btn = _NavTabButton(page, label, self)
            btn.clicked.connect(lambda checked=False, k=page: self._request_navigation(k))
            self.buttons[page] = btn
            layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.set_current_page("home", animate=False)

    def set_back_visible(self, visible: bool) -> None:
        self.back_button.setVisible(bool(visible))

    def set_update_badge(self, active: bool) -> None:
        btn = self.buttons.get("options")
        if btn is not None:
            btn.set_badge(active)

    # ------------------------------------------------------------------ #
    # Sliding highlight pill animation                                     #
    # ------------------------------------------------------------------ #

    def _on_pill_step(self, value: object) -> None:
        self._pill_y = float(value)
        self.update()

    def _set_active_button(self, button: _NavTabButton | None, *, animate: bool = True) -> None:
        self._active_button = button
        if button is None:
            self.update()
            return
        target_y = float(button.y())
        target_h = float(button.height() or SIDE_RAIL_BTN_H)
        if not animate or not self.isVisible() or not self._pill_initialized or button.height() <= 0:
            self._pill_anim.stop()
            self._pill_y = target_y
            self._pill_height = target_h
            self._pill_initialized = button.height() > 0
            self.update()
            return
        if abs(target_y - self._pill_y) < 0.5 and self._pill_anim.state() != QAbstractAnimation.State.Running:
            self._pill_y = target_y
            self._pill_height = target_h
            self.update()
            return
        self._pill_anim.stop()
        self._pill_anim.setStartValue(self._pill_y)
        self._pill_anim.setEndValue(target_y)
        self._pill_height = target_h
        self._pill_anim.start()

    def set_current_page(self, page: str, *, animate: bool = True) -> None:
        changed = page != self._page
        self._page = page
        for key, btn in self.buttons.items():
            is_active = key == page
            btn.set_active(is_active, animate=changed)
            color = self._accent if is_active else MUTED
            if self._icon_colors.get(key) != color:
                btn.setIcon(navigation_icon(key, color))
                self._icon_colors[key] = color

        self._set_active_button(self.buttons.get(page), animate=animate and changed)

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors["btn_primary"]
        for btn in self.buttons.values():
            btn.set_accent(self._accent)
        self.set_current_page(self._page, animate=False)

    def _request_navigation(self, page: str) -> None:
        self.navigation_requested.emit(page)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)  # glass backdrop
        if self._active_button is not None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            pill = QColor(self._accent)
            pill.setAlpha(46)
            painter.setBrush(pill)
            pill_x = (self.width() - SIDE_RAIL_BTN_W) / 2.0
            pill_radius = float(theme.scaled_radius(theme.RADIUS_BUTTON))
            painter.drawRoundedRect(
                QRectF(pill_x, self._pill_y, SIDE_RAIL_BTN_W, self._pill_height),
                pill_radius,
                pill_radius,
            )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._active_button is not None and not self._pill_initialized:
            self._set_active_button(self._active_button, animate=False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._active_button is not None and self._pill_anim.state() != QAbstractAnimation.State.Running:
            self._pill_y = float(self._active_button.y())
            self._pill_height = float(self._active_button.height() or SIDE_RAIL_BTN_H)
            self._pill_initialized = self._active_button.height() > 0


def _resolve_account_skin_path(account: dict) -> Path | None:
    acc_type = str(account.get("type") or "offline")
    username = str(account.get("username") or "").strip().lower()
    account_id = str(account.get("id") or "")
    try:
        from wisc.services.skins import (
            get_default_skin,
            get_skins_dir,
            load_active_skin_choice,
            load_offline_cosmetics,
        )

        if acc_type == "ely" and username:
            ely_cache = get_skins_dir() / f"ely_{username}.png"
            if ely_cache.is_file():
                return ely_cache
        elif acc_type == "microsoft" and username:
            ms_cache = get_skins_dir() / f"ms_{username}.png"
            if ms_cache.is_file():
                return ms_cache
        elif acc_type == "offline":
            if account_id:
                cosmetics = load_offline_cosmetics(account_id)
                custom = str(cosmetics.get("custom_path") or "").strip()
                if custom and Path(custom).is_file():
                    return Path(custom)
                default_path = get_default_skin(cosmetics.get("model", "classic"))
                if default_path.is_file():
                    return default_path
            choice = load_active_skin_choice()
            custom = str(choice.get("custom_path") or "").strip()
            if custom and Path(custom).is_file():
                return Path(custom)
    except Exception:
        pass
    return None


def _account_face_pixmap(skin_path: Path | str | None, size: int = 18) -> QPixmap:
    skin = artwork_image(str(skin_path)) if skin_path else QPixmap()
    if skin.isNull():
        skin = artwork_image(str(ASSETS_DIR / "skins" / "default_steve.png"))
    face = skin.copy(8, 8, 8, 8).scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation,
    )
    if skin.width() >= 64 and skin.height() >= 32:
        hat = skin.copy(40, 8, 8, 8).scaled(
            size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation,
        )
        hat_painter = QPainter(face)
        hat_painter.drawPixmap(0, 0, hat)
        hat_painter.end()
    rounded = QPixmap(size, size)
    rounded.fill(Qt.GlobalColor.transparent)
    p = QPainter(rounded)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0.0, 0.0, float(size), float(size)), 4.0, 4.0)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, face)
    p.end()
    return rounded


def _account_type_label(acc_type: str) -> str:
    return {"microsoft": "Microsoft", "ely": "Ely.by", "offline": "Offline"}.get(acc_type, "Account")


class _AccountRowButton(QAbstractButton):
    """One-tap account switch row inside AccountViewerPopup."""

    def __init__(self, account: dict, active: bool, accent: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.account_id = str(account.get("id") or "")
        self._active = active
        self._accent = accent
        self._hovered = False
        self.setFixedHeight(44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(10)

        face_label = QLabel()
        face_label.setFixedSize(22, 22)
        face_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        face_label.setPixmap(_account_face_pixmap(account.get("_skin_path"), 22))
        layout.addWidget(face_label)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        name_lbl = ElidedLabel(str(account.get("username") or "Player"))
        name_lbl.setFont(ui_font(theme.FONT_BODY, bold=True))
        name_lbl.setStyleSheet(f"color: {TEXT}; background: transparent;")
        name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(name_lbl)

        type_lbl = QLabel(_account_type_label(str(account.get("type") or "offline")))
        type_lbl.setFont(ui_font(theme.FONT_DETAIL))
        type_lbl.setStyleSheet(f"color: {MUTED}; background: transparent;")
        type_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(type_lbl)
        layout.addLayout(text_col, 1)

        if active:
            check_lbl = QLabel()
            check_lbl.setFixedSize(16, 16)
            check_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            check_lbl.setPixmap(ui_pixmap("check", accent, 14))
            layout.addWidget(check_lbl)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        if not (self._hovered or self.isDown() or self._active):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        alpha = 26 if self.isDown() else (18 if self._hovered else 10)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, alpha))
        radius = theme.scaled_radius(theme.RADIUS_BUTTON)
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)


class AccountViewerPopup(QWidget):
    """Glass popup listing all accounts for one-tap switching plus a Manage button."""

    account_selected = pyqtSignal(str)
    manage_requested = pyqtSignal()
    closed = pyqtSignal()

    _CARD_WIDTH = 280
    _SHADOW_PAD_X = 12
    _SHADOW_PAD_TOP = 8
    _SHADOW_PAD_BOTTOM = 16

    def __init__(self, anchor: QWidget | None = None):
        super().__init__(
            anchor.window() if anchor is not None else None,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self._anchor = anchor
        self._accent = theme.DEFAULT_ACCENT
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAutoFillBackground(False)
        self.setFixedWidth(self._CARD_WIDTH + self._SHADOW_PAD_X * 2)

        self._closing = False
        self._target_pos = QPoint(0, 0)
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self._anim.finished.connect(self._on_anim_finished)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            self._SHADOW_PAD_X + 1,
            self._SHADOW_PAD_TOP + 1,
            self._SHADOW_PAD_X + 1,
            self._SHADOW_PAD_BOTTOM + 1,
        )
        outer.setSpacing(0)

        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 11, 14, 11)
        header_layout.setSpacing(8)
        title = QLabel("Accounts")
        title.setFont(ui_font(theme.FONT_BODY, bold=True))
        title.setStyleSheet(f"color: {TEXT}; background: transparent;")
        header_layout.addWidget(title)
        header_layout.addStretch(1)
        self._count_label = QLabel("")
        self._count_label.setFont(ui_font(theme.FONT_DETAIL))
        self._count_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        header_layout.addWidget(self._count_label)
        outer.addWidget(header)

        top_div = QFrame()
        top_div.setFixedHeight(1)
        top_div.setStyleSheet(f"background: rgba(255, 255, 255, {theme.GLASS_BORDER_ALPHA}); border: none;")
        outer.addWidget(top_div)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setStyleSheet("background: transparent;")

        self._list_host = QWidget()
        self._list_host.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(6, 6, 6, 6)
        self._list_layout.setSpacing(4)
        self._scroll.setWidget(self._list_host)
        outer.addWidget(self._scroll)

        bot_div = QFrame()
        bot_div.setFixedHeight(1)
        bot_div.setStyleSheet(f"background: rgba(255, 255, 255, {theme.GLASS_BORDER_ALPHA}); border: none;")
        outer.addWidget(bot_div)

        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(8, 8, 8, 8)
        self.manage_button = GlassButton("Manage accounts")
        self.manage_button.setFixedHeight(34)
        self.manage_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_button.clicked.connect(self._on_manage)
        footer_layout.addWidget(self.manage_button)
        outer.addWidget(footer)

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        self.update()

    def _on_manage(self) -> None:
        self.close_animated(animate=not reduced_motion(self))
        self.manage_requested.emit()

    def set_accounts(self, accounts: list[dict], active_id: str | None) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._count_label.setText(f"{len(accounts)}")
        if not accounts:
            empty = QLabel("No accounts")
            empty.setFont(ui_font(theme.FONT_DETAIL))
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {MUTED}; padding: 14px; background: transparent;")
            self._list_layout.addWidget(empty)
        else:
            for acc in accounts:
                aid = str(acc.get("id") or "")
                row = _AccountRowButton(acc, aid == active_id, self._accent, self._list_host)
                row.clicked.connect(lambda checked=False, target=aid: self._pick(target))
                self._list_layout.addWidget(row)
        self._sync_height()

    def _pick(self, account_id: str) -> None:
        self.close_animated(animate=not reduced_motion(self))
        self.account_selected.emit(account_id)

    def _sync_height(self) -> None:
        self._list_host.adjustSize()
        content_h = self._list_host.sizeHint().height()
        self._scroll.setFixedHeight(min(220, max(48, content_h)))
        self.adjustSize()

    def _on_anim_step(self, value: object) -> None:
        progress = float(value)
        offset = round((1.0 - progress) * -8.0)
        self.move(self._target_pos.x(), self._target_pos.y() + offset)
        self.setWindowOpacity(max(0.0, min(1.0, progress)))

    def _on_anim_finished(self) -> None:
        if self._closing:
            self._closing = False
            self.hide()
            self.setWindowOpacity(1.0)
        else:
            self.move(self._target_pos)
            self.setWindowOpacity(1.0)

    def open_for(self, anchor: QWidget) -> None:
        self._anchor = anchor
        self._closing = False
        self._anim.stop()
        self._sync_height()
        anchor_bottom_right = anchor.mapToGlobal(QPoint(anchor.width(), anchor.height()))
        x = anchor_bottom_right.x() - (self.width() - self._SHADOW_PAD_X)
        y = anchor_bottom_right.y() + 14 - self._SHADOW_PAD_TOP
        screen = QApplication.screenAt(anchor_bottom_right) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 8, min(x, avail.right() - self.width() - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - self.height() - 8))
        self._target_pos = QPoint(x, y)
        if reduced_motion(self):
            self.move(self._target_pos)
            self.setWindowOpacity(1.0)
            self.show()
        else:
            self.move(x, y - 8)
            self.setWindowOpacity(0.0)
            self.show()
            self._anim.setDuration(180)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim.setStartValue(0.0)
            self._anim.setEndValue(1.0)
            self._anim.start()
        self.raise_()

    def close_animated(self, *, animate: bool = True) -> None:
        if not self.isVisible():
            self._closing = False
            self._anim.stop()
            return
        if not animate or reduced_motion(self):
            self._closing = False
            self._anim.stop()
            self.hide()
            self.setWindowOpacity(1.0)
            return
        if self._closing:
            return
        self._closing = True
        current = self.windowOpacity()
        self._anim.stop()
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.setStartValue(current)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def mousePressEvent(self, event) -> None:
        if not self.rect().contains(event.pos()):
            if isinstance(self._anchor, AccountViewerButton):
                local = self._anchor.mapFromGlobal(event.globalPosition().toPoint())
                if self._anchor.rect().contains(local):
                    self._anchor.mark_popup_dismissed_by_anchor()
                    self.close_animated(animate=not reduced_motion(self))
                    event.accept()
                    return
            self.close_animated(animate=not reduced_motion(self))
            event.accept()
            return
        super().mousePressEvent(event)

    def hideEvent(self, event) -> None:
        self._anim.stop()
        self._closing = False
        if isinstance(self._anchor, AccountViewerButton):
            local = self._anchor.mapFromGlobal(QCursor.pos())
            if self._anchor.rect().contains(local):
                self._anchor.mark_popup_dismissed_by_anchor()
        super().hideEvent(event)
        self.closed.emit()

    def paintEvent(self, event) -> None:
        card_rect = QRectF(
            float(self._SHADOW_PAD_X),
            float(self._SHADOW_PAD_TOP),
            max(0.0, float(self.width() - self._SHADOW_PAD_X * 2)),
            max(0.0, float(self.height() - self._SHADOW_PAD_TOP - self._SHADOW_PAD_BOTTOM)),
        )
        if card_rect.width() <= 0.0 or card_rect.height() <= 0.0:
            return
        painter = QPainter(self)
        draw_edge_glow(
            painter,
            card_rect,
            radius=float(theme.scaled_radius(theme.RADIUS_CARD)),
            spread=11.0,
            y_offset=3.0,
            max_alpha=68,
        )
        paint_glass(self, painter, radius=theme.RADIUS_CARD, opacity=theme.GLASS_OPACITY, bounds=card_rect, border=True)
        painter.end()


class AccountViewerButton(QAbstractButton):
    """Titlebar account button matching ProgressViewerButton styling, opening a quick-switch popup."""

    account_switched = pyqtSignal(str)
    manage_requested = pyqtSignal()

    _HEIGHT = 34
    _MAX_WIDTH = 178

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._username = "Player"
        self._face = _account_face_pixmap(None, 20)
        self._hovered = False
        self._accent = theme.DEFAULT_ACCENT
        self._popup: AccountViewerPopup | None = None
        self._suppress_next_toggle = False

        self.setFixedHeight(self._HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Accounts")
        self.setAccessibleName("Accounts")
        self.setFont(ui_font(theme.FONT_DETAIL, bold=True))
        self.clicked.connect(self.toggle_popup)
        self._sync_width()

    def mark_popup_dismissed_by_anchor(self) -> None:
        self._suppress_next_toggle = True
        QTimer.singleShot(350, self._clear_suppress_toggle)

    def _clear_suppress_toggle(self) -> None:
        self._suppress_next_toggle = False

    def _sync_width(self) -> None:
        text_w = self.fontMetrics().horizontalAdvance(self._username)
        width = min(self._MAX_WIDTH, max(80, 9 + 20 + 8 + text_w + 12))
        self.setFixedWidth(width)

    def set_account(self, username: str, skin_path: Path | str | None = None) -> None:
        self._username = (username or "Player").strip() or "Player"
        self._face = _account_face_pixmap(skin_path, 20)
        self._sync_width()
        self.update()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors.get("btn_primary", theme.DEFAULT_ACCENT)
        if self._popup is not None:
            self._popup.set_accent(self._accent)
        self.update()

    def sync_appearance(self) -> None:
        if self._popup is not None:
            self._popup.update()
        self.update()

    def _ensure_popup(self) -> AccountViewerPopup:
        if self._popup is None:
            self._popup = AccountViewerPopup(self)
            self._popup.set_accent(self._accent)
            self._popup.account_selected.connect(self._on_account_selected)
            self._popup.manage_requested.connect(self.manage_requested.emit)
            self._popup.closed.connect(self.update)
        return self._popup

    def _on_account_selected(self, account_id: str) -> None:
        from wisc.core.storage import set_active_account

        if set_active_account(account_id):
            self.account_switched.emit(account_id)

    def toggle_popup(self) -> None:
        if self._suppress_next_toggle:
            self._suppress_next_toggle = False
            return
        popup = self._ensure_popup()
        if popup.isVisible() and not popup._closing:
            popup.close_animated(animate=not reduced_motion(self))
            self.update()
            return
        from wisc.core.storage import load_accounts

        data = load_accounts()
        accounts = [
            {**a, "_skin_path": a.get("_skin_path") or _resolve_account_skin_path(a)}
            for a in data.get("accounts", []) if isinstance(a, dict)
        ]
        active_id = data.get("active_account_id")
        popup.set_accounts(accounts, active_id)
        popup.open_for(self)
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        popup_open = self._popup is not None and self._popup.isVisible() and not self._popup._closing
        paint_glass_control(
            self,
            painter,
            theme.RADIUS_BUTTON,
            pressed=self.isDown() or popup_open,
            border=True,
        )
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        face_y = (self.height() - 20) // 2
        painter.drawPixmap(9, face_y, self._face)
        text_x = 9 + 20 + 8
        text_w = max(0, self.width() - text_x - 10)
        painter.setFont(self.font())
        painter.setPen(QColor(TEXT))
        elided = painter.fontMetrics().elidedText(self._username, Qt.TextElideMode.ElideRight, text_w)
        painter.drawText(QRectF(float(text_x), 0.0, float(text_w), float(self.height())),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        painter.end()


class NotificationButton(QAbstractButton):
    """Titlebar notifications button matching ProgressViewerButton & AccountViewerButton."""

    _WIDTH = 36
    _HEIGHT = 34

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hovered = False
        self._open = False
        self._unread = False
        self._accent = theme.DEFAULT_ACCENT

        self.setFixedSize(self._WIDTH, self._HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Notifications")
        self.setAccessibleName("Notifications")

    def set_open(self, opened: bool) -> None:
        opened = bool(opened)
        if opened:
            self._unread = False
        if self._open != opened:
            self._open = opened
        self.update()

    def set_unread(self, unread: bool) -> None:
        unread = bool(unread) and not self._open
        if self._unread != unread:
            self._unread = unread
            self.update()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors.get("btn_primary", theme.DEFAULT_ACCENT)
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        paint_glass_control(
            self,
            painter,
            theme.RADIUS_BUTTON,
            pressed=self.isDown() or self._open,
            border=True,
        )
        icon_color = TEXT if (self._open or self._hovered or self._unread) else MUTED
        pm = ui_pixmap("bell", icon_color, 16)
        if not pm.isNull():
            x = (self.width() - 16) // 2
            y = (self.height() - 16) // 2
            painter.drawPixmap(x, y, pm)
        if self._unread:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self._accent))
            painter.drawEllipse(QRectF(self.width() - 11.5, 6.5, 6.0, 6.0))
        painter.end()


class TitleBar(GlassPanel):
    """Slim top bar: brand on the left, window controls on the right. No nav buttons."""

    navigation_requested = pyqtSignal(str)  # kept for compatibility; not emitted

    def __init__(self, window: QMainWindow):
        super().__init__(radius=theme.RADIUS_SQUARE, border=False)
        self._window = window
        self.setFixedHeight(TITLE_BAR_HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 0, 12, 0)
        row.setSpacing(0)

        # Brand
        brand = QHBoxLayout()
        brand.setContentsMargins(4, 0, 0, 0)
        brand.setSpacing(8)
        logo = QLabel()
        logo.setContentsMargins(0, 0, 0, 1)
        logo.setPixmap(artwork_image(str(ASSETS_DIR / "icons" / "wisc_mark.png")).scaledToHeight(
            19, Qt.TransformationMode.SmoothTransformation,
        ))
        brand.addWidget(logo)
        title_label = text_label("Wisc", 18)
        title_label.setFont(theme.display_brand_font(18))
        title_label.setStyleSheet(f"color: {TEXT};")
        brand.addWidget(title_label)
        row.addLayout(brand)
        row.addStretch(1)

        self.progress_button = ProgressViewerButton(self)
        row.addWidget(self.progress_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(8)
        self.notification_button = NotificationButton(self)
        row.addWidget(self.notification_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(8)
        self.account_button = AccountViewerButton(self)
        row.addWidget(self.account_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(8)
        divider = QFrame(self)
        divider.setFixedSize(1, 18)
        divider.setStyleSheet(f"background: rgba(255, 255, 255, {theme.GLASS_BORDER_ALPHA}); border: none;")
        row.addWidget(divider, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(6)

        # Window controls
        self.window_buttons: dict[str, WindowButton] = {}
        for action in ("minimize", "maximize", "close"):
            button = WindowButton(action, window)
            self.window_buttons[action] = button
            row.addWidget(button)

        self._accent = theme.DEFAULT_ACCENT
        # Legacy compat: kept so app.py's apply_theme can still call title_bar.apply_theme
        self.buttons: dict[str, _NavTabButton] = {}

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors["btn_primary"]
        self.progress_button.apply_theme(colors)
        self.notification_button.apply_theme(colors)
        self.account_button.apply_theme(colors)
        for button in self.window_buttons.values():
            button._accent = self._accent
            button.update()

    def sync_appearance(self) -> None:
        self.progress_button.sync_appearance()
        self.account_button.sync_appearance()

    def set_current_page(self, page: str) -> None:
        """No-op — navigation state is now owned by SideRail."""
        pass

    def is_drag_area(self, point: QPoint) -> bool:
        widget = self.childAt(point)
        while widget is not None and widget is not self:
            if isinstance(widget, QAbstractButton):
                return False
            widget = widget.parentWidget()
        return True

    def window_button_at(self, point: QPoint) -> WindowButton | None:
        widget = self.childAt(point)
        while widget is not None and widget is not self:
            if isinstance(widget, WindowButton):
                return widget
            widget = widget.parentWidget()
        return None

    def update_window_state(self) -> None:
        button = self.window_buttons["maximize"]
        label = "Restore" if self._window.window_maximized else "Maximize"
        button.setToolTip(label)
        button.setAccessibleName(label)
        for control in self.window_buttons.values():
            control.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._window.start_system_move(event.globalPosition().toPoint()):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)




class FramelessWindow(QMainWindow):
    """Qt controls on every desktop, with optional native Windows integration."""

    def __init__(self):
        super().__init__()
        self._native: NativeWindow | None = None
        self._native_frame_ready = False
        self._pending_action: str | None = None
        self._pressed_window_button: WindowButton | None = None
        self._hovered_window_button: WindowButton | None = None
        self._in_native_resize = False
        self._resize_repaint = False
        self._frame_setup = QTimer(self)
        self._frame_setup.setSingleShot(True)
        self._frame_setup.timeout.connect(self._install_native_frame)
        self._state_refresh = QTimer(self)
        self._state_refresh.setSingleShot(True)
        self._state_refresh.timeout.connect(self._refresh_window_state)
        self._action_timeout = QTimer(self)
        self._action_timeout.setSingleShot(True)
        self._action_timeout.timeout.connect(self._finish_window_action)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._geometry = WindowGeometry(self)

    @property
    def window_maximized(self) -> bool:
        if self.isFullScreen():
            return True
        if self._native is not None and self._native.valid:
            return self._native.maximized
        return self.isMaximized()

    @property
    def native_geometry_available(self) -> bool:
        return self._native is not None and self._native.valid

    def start_system_move(self, position: QPoint) -> bool:
        return self._geometry.start_move(position)

    def toggle_maximized(self) -> None:
        self.request_window_action("maximize")

    def request_window_action(self, action: str) -> None:
        if action not in ("minimize", "maximize", "restore", "close"):
            raise ValueError(f"Unknown window action: {action}")
        native = self._native
        if native is None or not native.valid:
            if action == "minimize":
                self.showMinimized()
            elif action == "maximize":
                self.showNormal() if self.window_maximized else self.showMaximized()
            elif action == "restore":
                self.showNormal()
            else:
                self.close()
            self._refresh_window_state()
            return
        self._refresh_window_state()
        if self._pending_action is not None and action != "close":
            return
        if action == "minimize" and native.minimized:
            return
        command = "restore" if action == "maximize" and native.maximized else action
        self._pending_action = command
        if not native.command(command):
            self._pending_action = None
            return
        self._action_timeout.start(500)

    def showEvent(self, event) -> None:
        # Configure before the native ShowWindow so DWM sees a normal window on opening.
        self._install_native_frame()
        super().showEvent(event)
        self._frame_setup.start(0)

    def _install_native_frame(self) -> None:
        if not self.isVisible() or sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        from wisc.ui.native import NativeWindow

        handle = int(self.winId())
        if self._native is not None and self._native.handle.value == handle and self._native_frame_ready:
            return
        if self._native is None or self._native.handle.value != handle:
            self._native = NativeWindow(handle)
        self._native_frame_ready = True
        self._native.configure()
        self._refresh_window_state()

    def _finish_window_action(self) -> None:
        self._pending_action = None
        self._refresh_window_state()

    def _refresh_window_state(self) -> None:
        native = self._native
        if native is not None and native.valid:
            action = self._pending_action
            complete = ((action == "minimize" and native.minimized)
                        or (action == "maximize" and native.maximized and not native.minimized)
                        or (action == "restore" and not native.maximized and not native.minimized))
            if complete:
                self._pending_action = None
                self._action_timeout.stop()
        title_bar = getattr(self, "title_bar", None)
        if title_bar is not None:
            title_bar.update_window_state()

    def _hit_test(self, point: QPoint) -> int:
        native = self._native
        minimized = native is not None and native.valid and native.minimized
        if not self.window_maximized and not minimized and not self.isFullScreen():
            left, right = point.x() < 6, point.x() >= self.width() - 6
            top, bottom = point.y() < 6, point.y() >= self.height() - 6
            if top and left:
                return 13
            if top and right:
                return 14
            if bottom and left:
                return 16
            if bottom and right:
                return 17
            if left or right:
                return 10 if left else 11
            if top or bottom:
                return 12 if top else 15
        title_bar = getattr(self, "title_bar", None)
        if title_bar is not None and title_bar.geometry().contains(point):
            local = title_bar.mapFrom(self, point)
            button = title_bar.window_button_at(local)
            if button is not None:
                return {"minimize": 8, "maximize": 9, "close": 20}[button.action]
            if title_bar.is_drag_area(local):
                return 2
        return 1

    def _message_point(self, lparam: int, *, screen: bool) -> QPoint:
        x, y = self._native.client_point(lparam, screen=screen)
        scale = self.devicePixelRatioF()
        return QPoint(round(x / scale), round(y / scale))

    def _window_button_at(self, point: QPoint) -> WindowButton | None:
        title_bar = getattr(self, "title_bar", None)
        if title_bar is None or not title_bar.geometry().contains(point):
            return None
        return title_bar.window_button_at(title_bar.mapFrom(self, point))

    def _set_native_hover(self, button: WindowButton | None) -> None:
        if button is self._hovered_window_button:
            return
        previous, self._hovered_window_button = self._hovered_window_button, button
        for control in (previous, button):
            if control is not None:
                control.native_hover = control is button
                control.update()

    def _release_window_button(self) -> WindowButton | None:
        button, self._pressed_window_button = self._pressed_window_button, None
        if button is not None:
            button.setDown(False)
            self._native.release_capture()
        return button

    def nativeEvent(self, event_type, message):
        if (getattr(self, "_native_frame_ready", False) and sys.platform == "win32"
                and event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG")):
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            kind = msg.message
            if kind == 0x0014:  # WM_ERASEBKGND: avoid default GDI white background clearing.
                return True, 1
            if kind == 0x0083:  # WM_NCCALCSIZE: keep the client caption with native window styles.
                self._native.calculate_client_bounds(msg.lParam)
                return True, 0
            if kind == 0x0084:  # WM_NCHITTEST: native edges, caption, and system-button regions.
                return True, self._hit_test(self._message_point(msg.lParam, screen=True))
            if kind == 0x00A0:  # WM_NCMOUSEMOVE; leave unclaimed so Windows can show Snap Layouts.
                self._set_native_hover(self._window_button_at(self._message_point(msg.lParam, screen=True)))
                self._native.track_leave()
            elif kind == 0x02A2:
                self._set_native_hover(None)
            elif kind == 0x00A1:  # WM_NCLBUTTONDOWN on a custom system button.
                button = self._window_button_at(self._message_point(msg.lParam, screen=True))
                if button is not None:
                    install_focus_cues().pointer_input()
                    popup = QApplication.activePopupWidget()
                    if popup is not None:
                        popup.close()
                    self._pressed_window_button = button
                    button.setDown(True)
                    self._native.capture()
                    return True, 0
            elif kind in (0x0200, 0x0202, 0x00A2) and self._pressed_window_button is not None:
                point = self._message_point(msg.lParam, screen=kind == 0x00A2)
                current = self._window_button_at(point)
                if kind == 0x0200:
                    self._pressed_window_button.setDown(current is self._pressed_window_button)
                else:
                    pressed = self._release_window_button()
                    if current is pressed:
                        self.request_window_action(pressed.action)
                return True, 0
            elif kind in (0x001F, 0x0215):  # Cancel/capture loss must not leave a pressed glyph.
                self._release_window_button()
            elif kind == 0x0231:  # WM_ENTERSIZEMOVE: Windows runs its own modal message loop.
                self._in_native_resize = True
            elif kind == 0x0232:  # WM_EXITSIZEMOVE.
                self._in_native_resize = False
                self.update()
            if kind in (0x0005, 0x0047, 0x0006, 0x0018):
                if not self._state_refresh.isActive():
                    self._state_refresh.start(0)
            elif kind == 0x007D:
                self._native_frame_ready = False
                self._frame_setup.start(0)
        # Calling QWidget.nativeEvent here recurses through PyQt's protected virtual wrapper.
        return False, 0

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.WinIdChange and hasattr(self, "_frame_setup"):
            self._native_frame_ready = False
            self._native = None
            self._frame_setup.start(0)
        return super().event(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_state_refresh"):
            self._state_refresh.start(0)
            self._native_frame_ready = False
            self._frame_setup.start(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        if event.isAccepted():
            if self._native is not None:
                self._native.release()
            self._frame_setup.stop()
            self._state_refresh.stop()
            self._action_timeout.stop()
            self._geometry.cancel()
            self._pending_action = None
            self._in_native_resize = False
