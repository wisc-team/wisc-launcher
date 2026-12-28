"""Qt Home composition; service actions are delivered through explicit signals."""

from dataclasses import dataclass, replace
from math import ceil
from pathlib import Path
from typing import Sequence

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme as theme
from wisc.ui.components import (
    ElidedLabel, GlassButton,
    artwork_image, asset_icon, draw_edge_glow, paint_glass_border, played_ago,
)
from wisc.ui.images import ContentImages
from wisc.ui.theme import ui_font


@dataclass(frozen=True)
class HomeProfile:
    id: str
    name: str
    version: str
    loader: str
    artwork: Path
    icon: Path
    installed: bool = True
    last_played: float | None = None
    wisc_client: bool = False
    fps_boost: bool = False


class _ActionPillOverlay(QWidget):
    """Draw one unified outer border and subtle internal dividers over the play pill."""

    def __init__(self, pill: "_ActionPill"):
        super().__init__(pill)
        self._pill = pill
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, event) -> None:
        if theme.BORDER_WIDTH <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = theme.BORDER_WIDTH * 0.5
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        for button in self._pill.divider_buttons:
            x = float(button.x())
            if x > 0:
                painter.drawLine(QPointF(x, inset + 4.0), QPointF(x, float(self.height()) - inset - 4.0))
        if self._pill._row.count() > 1:
            second = self._pill._row.itemAt(1).widget()
            if second is not None:
                first_x = float(second.x())
                painter.setClipRect(QRectF(first_x, 0.0, float(self.width()) - first_x, float(self.height())))
        paint_glass_border(painter, QRectF(self.rect()), theme.scaled_radius(10.0))


class _ActionPill(QWidget):
    """United segmented action pill for Play + Edit + Folder + Logs."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.divider_buttons: list[QWidget] = []
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(0)
        self._overlay = _ActionPillOverlay(self)

    def add_button(self, button: QWidget, *, divider_before: bool = False) -> None:
        if divider_before:
            self.divider_buttons.append(button)
        self._row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self._overlay.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())
        self._overlay.raise_()


class HomePage(QWidget):
    profile_selected = pyqtSignal(object)
    launch_requested = pyqtSignal(str)
    cancel_requested = pyqtSignal()
    operation_changed = pyqtSignal(object, object)
    edit_requested = pyqtSignal(str)
    folder_requested = pyqtSignal(str)
    action_requested = pyqtSignal(str, str)
    create_requested = pyqtSignal()
    library_requested = pyqtSignal()
    logs_requested = pyqtSignal()
    account_requested = pyqtSignal()

    def __init__(self, profiles: Sequence[HomeProfile], colors: dict[str, str], *,
                 username: str = "Player", selected_id: str | None = None,
                 parent: QWidget | None = None, images: ContentImages | None = None):
        super().__init__(parent)
        if len({profile.id for profile in profiles}) != len(profiles):
            raise ValueError("Home profile IDs must be unique.")
        self._profiles = list(profiles)
        self._profiles_by_id = {profile.id: profile for profile in profiles}
        self._images = images
        self._accent = colors["btn_primary"]
        self._accent_text = colors.get("btn_primary_text", theme.TEXT)
        self._action_icons: dict[str, QIcon] = {}
        self._selected: HomeProfile | None = None
        self._busy = False
        self._content_busy = False
        self._running = False
        self._shadow_cache: QImage | None = None
        self._shadow_key: tuple | None = None
        self._notice = QTimer(self)
        self._notice.setSingleShot(True)
        self._notice.timeout.connect(self._restore_status)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 24, 32, 50)
        layout.setSpacing(0)

        layout.addStretch(1)

        # --- Unified bottom bar: profile identity + switcher (left) | Play + actions (right) ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 0, 0, 0)
        bottom_bar.setSpacing(16)

        self.profile_icon = QLabel()
        self.profile_icon.setFixedSize(64, 64)
        self.profile_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bottom_bar.addWidget(self.profile_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.identity_container = QWidget()
        identity = QVBoxLayout(self.identity_container)
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(2)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self.title = ElidedLabel()
        self.title.setFont(ui_font(theme.FONT_HERO, bold=True, family=theme.DISPLAY_FONT_FAMILY))
        self.title.setFixedHeight(52)
        self._apply_text_glow(self.title, blur=14.0, alpha=120)
        title_row.addWidget(self.title, 100)

        seg_radius = 10.0
        self.switch_profile_button = GlassButton("", opacity=theme.HOME_CONTROL_OPACITY)
        self.switch_profile_button.setFixedSize(36, 36)
        self.switch_profile_button.setIconSize(QSize(18, 18))
        self.switch_profile_button.setToolTip("Switch profile")
        self.switch_profile_button.setAccessibleName("Switch profile")
        self.switch_profile_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.switch_profile_button.clicked.connect(self.library_requested.emit)
        title_row.addWidget(self.switch_profile_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        identity.addLayout(title_row)

        self.details = ElidedLabel()
        self.details.setFont(ui_font(theme.FONT_LABEL))
        self._apply_text_glow(self.details, blur=10.0, alpha=110)
        identity.addWidget(self.details)
        bottom_bar.addWidget(self.identity_container, 1, Qt.AlignmentFlag.AlignVCenter)

        self._action_pill = _ActionPill()

        pill_h = theme.PRIMARY_BUTTON_HEIGHT + 6
        self.play_button = GlassButton(
            "",
            radius=(seg_radius, 0.0, 0.0, seg_radius),
            accented=True,
            border=True,
        )
        self.play_button.setObjectName("launch")
        self.play_button.setFont(theme.display_brand_font(15))
        self.play_button.setFixedWidth(theme.LAUNCH_BUTTON_WIDTH + 20)
        self.play_button.setFixedHeight(pill_h)
        self.play_button.setIconSize(QSize(18, 18))
        self.play_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_button.clicked.connect(self._play)
        self._action_pill.add_button(self.play_button)

        self.edit_button = GlassButton("", radius=(0.0, 0.0, 0.0, 0.0), opacity=theme.HOME_CONTROL_OPACITY, border=False)
        self.edit_button.setFixedSize(pill_h, pill_h)
        self.edit_button.setIconSize(QSize(18, 18))
        self.edit_button.setToolTip("Edit")
        self.edit_button.setAccessibleName("Edit")
        self.edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_button.clicked.connect(lambda: self._request(self.edit_requested))
        self._action_pill.add_button(self.edit_button)

        self.folder_button = GlassButton("", radius=(0.0, 0.0, 0.0, 0.0), opacity=theme.HOME_CONTROL_OPACITY, border=False)
        self.folder_button.setFixedSize(pill_h, pill_h)
        self.folder_button.setIconSize(QSize(18, 18))
        self.folder_button.setToolTip("Open folder")
        self.folder_button.setAccessibleName("Folder")
        self.folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.folder_button.clicked.connect(lambda: self._request(self.folder_requested))
        self._action_pill.add_button(self.folder_button)

        self.logs_button = GlassButton(
            "",
            radius=(0.0, seg_radius, seg_radius, 0.0),
            opacity=theme.HOME_CONTROL_OPACITY,
            border=False,
        )
        self.logs_button.setFixedSize(pill_h, pill_h)
        self.logs_button.setIconSize(QSize(18, 18))
        self.logs_button.setToolTip("Logs  (Ctrl+L)")
        self.logs_button.setAccessibleName("Logs")
        self.logs_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.logs_button.clicked.connect(self.logs_requested.emit)
        self._action_pill.add_button(self.logs_button)

        self.sync_appearance()
        bottom_bar.addWidget(self._action_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(bottom_bar)

        self.status = ElidedLabel("", self)
        self.status.setFont(ui_font(theme.FONT_DETAIL))
        self.status.setProperty("muted", True)
        self.status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._apply_text_glow(self.status, blur=10.0, alpha=110)
        self.status.hide()
        self._layout_status()

        if profiles:
            self.select_profile(selected_id if selected_id in self._profiles_by_id else profiles[0].id)
        else:
            self._set_title_text("No profiles")
            self.details.setText(self._empty_details_text())
            self._update_profile_icon(None)
            self._refresh_actions()
            self._restore_status()

    @property
    def selected_profile(self) -> HomeProfile | None:
        return self._selected

    def _update_profile_icon(self, profile: HomeProfile | None) -> None:
        fallback = ASSETS_DIR / "icons" / "icon_blocks" / "crafting_table.png"
        icon_path = profile.icon if profile is not None else fallback
        pm = artwork_image(str(icon_path))
        if pm.isNull():
            pm = artwork_image(str(fallback))
        if pm.isNull():
            self.profile_icon.clear()
            return
        size = 64
        dpr = max(1.0, float(self.devicePixelRatioF()))
        scaled = pm.scaled(
            int(round(size * dpr)),
            int(round(size * dpr)),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        # The scaled pixels already include the display scale. Match the painter's DPR.
        scaled.setDevicePixelRatio(dpr)
        rounded = QPixmap(scaled.size())
        rounded.setDevicePixelRatio(dpr)
        rounded.fill(Qt.GlobalColor.transparent)
        p = QPainter(rounded)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        radius = theme.scaled_radius(theme.RADIUS_CARD)
        clip.addRoundedRect(QRectF(0.0, 0.0, float(size), float(size)), radius, radius)
        p.setClipPath(clip)
        p.drawPixmap(0, 0, scaled)
        p.end()
        self.profile_icon.setPixmap(rounded)

    def set_account(self, username: str, skin_path: Path | str | None = None) -> None:
        # Account identity is now displayed in TitleBar.account_button.
        pass

    def set_profiles(self, profiles: Sequence[HomeProfile], selected_id: str | None = None) -> None:
        if len({profile.id for profile in profiles}) != len(profiles):
            raise ValueError("Home profile IDs must be unique.")
        self._profiles = list(profiles)
        self._profiles_by_id = {profile.id: profile for profile in profiles}
        if self._profiles:
            target_id = selected_id if selected_id in self._profiles_by_id else (
                self._selected.id if self._selected and self._selected.id in self._profiles_by_id
                else self._profiles[0].id
            )
            self._selected = None
            self.select_profile(target_id)
        else:
            self._selected = None
            self._set_title_text("No profiles")
            self.details.setText(self._empty_details_text())
            self._update_profile_icon(None)
            self._refresh_actions()
            self._restore_status()

    def select_profile(self, profile_id: str) -> None:
        if self._busy:
            return
        profile = self._profiles_by_id.get(profile_id)
        if profile is None:
            return
        self._selected = profile
        self._set_title_text(profile.name)
        self.details.setText(self._details_text(profile))
        self._update_profile_icon(profile)
        self._notice.stop()
        self._refresh_actions()
        self._restore_status()
        self.profile_selected.emit(profile)

    def sync_appearance(self) -> None:
        self._update_profile_icon(self._selected)
        self._shadow_key = None
        radius = round(float(theme.scaled_radius(10.0)), 2)
        self.play_button.setStyleSheet(
            "border: 0;"
            f"border-top-left-radius: {radius:g}px;"
            f"border-bottom-left-radius: {radius:g}px;"
            "border-top-right-radius: 0px;"
            "border-bottom-right-radius: 0px;"
        )
        self._action_pill.update()
        self.switch_profile_button.update()
        self.edit_button.update()
        self.folder_button.update()
        self.logs_button.update()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors["btn_primary"]
        self._accent_text = colors.get("btn_primary_text", theme.TEXT)
        self._action_icons.clear()
        self._refresh_actions()

    def show_notice(self, message: str, duration: int = 5000) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self._notice.start(duration)

    def set_operation(self, label: str | None, progress: int | None = None) -> None:
        """Update launch controls and publish progress to the window's shared host."""
        self._busy = bool(label)
        self._notice.stop()
        self.switch_profile_button.setEnabled(not self._busy)
        self._refresh_actions()
        self._restore_status()
        self.operation_changed.emit(label, progress)

    def _restore_status(self) -> None:
        self.status.setText("")
        self.status.hide()

    def set_running(self, running: bool) -> None:
        """Reflect an active game process on the launch button."""
        running = bool(running)
        if running == self._running:
            return
        self._running = running
        self._refresh_actions()

    def set_content_busy(self, busy: bool) -> None:
        """Disable profile editing/creation while mods or modpacks are installing."""
        busy = bool(busy)
        if busy == self._content_busy:
            return
        self._content_busy = busy
        self._refresh_actions()

    def _details_text(self, profile: HomeProfile) -> str:
        parts = [f"Minecraft {profile.version}", profile.loader]
        if profile.wisc_client:
            parts.append("Wisc Client")
        if profile.fps_boost:
            parts.append("FPS Boost")
        played = played_ago(profile.last_played)
        if played:
            parts.append(played)
        return "  \u00b7  ".join(parts)

    @staticmethod
    def _empty_details_text() -> str:
        return "Create your first profile to start playing."

    def _action_icon(self, name: str, color: str | None = None) -> QIcon:
        tint = color or self._accent_text
        key = f"{name}:{tint}"
        icon = self._action_icons.get(key)
        if icon is not None:
            return icon
        if name in {"edit", "folder", "logs", "switch"}:
            icon = self._vector_action_icon(name, tint)
        else:
            icon = asset_icon(ASSETS_DIR / "tab-icons" / f"{name}.svg", tint)
        self._action_icons[key] = icon
        return icon

    def _vector_action_icon(self, name: str, color: str) -> QIcon:
        dpr = max(2.0, float(self.devicePixelRatioF()))
        size = 18
        pm = QPixmap(int(round(size * dpr)), int(round(size * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "edit":
            path = QPainterPath()
            path.moveTo(11.8, 3.2)
            path.lineTo(14.8, 6.2)
            path.lineTo(6.3, 14.7)
            path.lineTo(2.8, 15.2)
            path.lineTo(3.3, 11.7)
            path.closeSubpath()
            p.drawPath(path)
            p.drawLine(QPointF(10.0, 5.0), QPointF(13.0, 8.0))
        elif name == "folder":
            path = QPainterPath()
            path.moveTo(2.5, 5.0)
            path.lineTo(2.5, 13.8)
            path.quadTo(2.5, 15.0, 3.7, 15.0)
            path.lineTo(14.3, 15.0)
            path.quadTo(15.5, 15.0, 15.5, 13.8)
            path.lineTo(15.5, 6.8)
            path.quadTo(15.5, 5.6, 14.3, 5.6)
            path.lineTo(8.8, 5.6)
            path.lineTo(7.3, 3.8)
            path.lineTo(3.7, 3.8)
            path.quadTo(2.5, 3.8, 2.5, 5.0)
            p.drawPath(path)
        elif name == "logs":
            p.drawRoundedRect(QRectF(2.5, 3.2, 13.0, 11.6), 2.4, 2.4)
            prompt = QPainterPath()
            prompt.moveTo(5.2, 7.0)
            prompt.lineTo(7.8, 9.2)
            prompt.lineTo(5.2, 11.4)
            p.drawPath(prompt)
            p.drawLine(QPointF(9.2, 11.4), QPointF(12.6, 11.4))
        elif name == "switch":
            # Opposing horizontal arrows (⇄)
            p.drawLine(QPointF(3.0, 6.2), QPointF(14.5, 6.2))
            top_arrow = QPainterPath()
            top_arrow.moveTo(11.5, 3.4)
            top_arrow.lineTo(14.5, 6.2)
            top_arrow.lineTo(11.5, 9.0)
            p.drawPath(top_arrow)
            p.drawLine(QPointF(15.0, 11.8), QPointF(3.5, 11.8))
            bot_arrow = QPainterPath()
            bot_arrow.moveTo(6.5, 9.0)
            bot_arrow.lineTo(3.5, 11.8)
            bot_arrow.lineTo(6.5, 14.6)
            p.drawPath(bot_arrow)
        p.end()
        return QIcon(pm)

    def _set_title_text(self, text: str) -> None:
        self.title.setMaximumWidth(self.title.fontMetrics().horizontalAdvance(text) + 6)
        self.title.setText(text)

    def update_played(self, profile_id: str, timestamp: float) -> None:
        """Show a fresh last-played label without reloading every profile."""
        profile = self._profiles_by_id.get(profile_id)
        if profile is None:
            return
        updated = replace(profile, last_played=timestamp)
        self._profiles_by_id[profile_id] = updated
        self._profiles = [updated if item.id == profile_id else item for item in self._profiles]
        if self._selected is not None and self._selected.id == profile_id:
            self._selected = updated
            self.details.setText(self._details_text(updated))

    def set_installed(self, profile_id: str, installed: bool = True) -> None:
        """Update a profile's installed state and refresh the launch button."""
        profile = self._profiles_by_id.get(profile_id)
        if profile is None or profile.installed == installed:
            return
        updated = replace(profile, installed=bool(installed))
        self._profiles_by_id[profile_id] = updated
        self._profiles = [updated if item.id == profile_id else item for item in self._profiles]
        if self._selected is not None and self._selected.id == profile_id:
            self._selected = updated
            self._refresh_actions()

    def _refresh_actions(self) -> None:
        selected = self._selected is not None
        has_profiles = bool(self._profiles)
        if not has_profiles:
            text = "New instance"
        elif self._busy:
            text = "Cancel"
        elif self._running:
            text = "Running"
        elif selected and self._selected.installed:
            text = "Play"
        else:
            text = "Install && Play"
        self.play_button.setText(text)
        self.play_button.setIcon(self._action_icon("stop" if self._busy else "play"))
        can_play = self._busy or (not has_profiles and not self._content_busy) or selected
        self.play_button.setEnabled(not self._running and can_play)
        self.edit_button.setIcon(self._action_icon("edit", theme.TEXT))
        self.folder_button.setIcon(self._action_icon("folder", theme.TEXT))
        self.logs_button.setIcon(self._action_icon("logs", theme.TEXT))
        self.switch_profile_button.setIcon(self._action_icon("switch", theme.TEXT))
        can_manage = selected and not self._busy and not self._running
        self.edit_button.setEnabled(can_manage and not self._content_busy)
        self.folder_button.setEnabled(can_manage)

    def _request(self, signal) -> None:
        if self._selected and not self._busy and not self._running:
            signal.emit(self._selected.id)

    def _play(self) -> None:
        if not self._profiles:
            self.create_requested.emit()
        elif self._busy:
            self.cancel_requested.emit()
        elif not self._running:
            self._request(self.launch_requested)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focused = QApplication.focusWidget()
            if isinstance(focused, QPushButton) and self.isAncestorOf(focused):
                focused.click()
                event.accept()
                return
            if not isinstance(focused, (QLineEdit, QPlainTextEdit, QComboBox)):
                self._play()
                event.accept()
                return
        super().keyPressEvent(event)

    def _layout_status(self) -> None:
        self.status.setGeometry(32, max(0, self.height() - 24), max(0, self.width() - 64), 18)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_status()

    def showEvent(self, event) -> None:
        if self._images is not None:
            self._images.set_visible(True)
        self._layout_status()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        if self._images is not None:
            self._images.set_visible(False)
        super().hideEvent(event)

    def _widget_rect(self, widget: QWidget, *, clamp_text: bool = False) -> QRect | None:
        if not widget.isVisible() or widget.width() <= 0 or widget.height() <= 0:
            return None
        w = widget.width()
        if clamp_text and isinstance(widget, QLabel):
            text = widget.text()
            if not text:
                return None
            w = min(w, widget.fontMetrics().horizontalAdvance(text) + 8)
        return QRect(widget.mapTo(self, QPoint(0, 0)), QSize(w, widget.height()))

    @staticmethod
    def _rect_key(rect: QRect | None) -> tuple[int, int, int, int] | None:
        return None if rect is None else (rect.x(), rect.y(), rect.width(), rect.height())

    @staticmethod
    def _apply_text_glow(widget: QWidget, *, blur: float = 12.0, alpha: int = 160) -> None:
        effect = QGraphicsDropShadowEffect(widget)
        effect.setBlurRadius(blur)
        effect.setOffset(0.0, 0.0)
        effect.setColor(QColor(0, 0, 0, alpha))
        widget.setGraphicsEffect(effect)

    def _ensure_shadow_cache(self) -> QImage | None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return None
        dpr = max(1.0, float(self.devicePixelRatioF()))
        icon_rect = self._widget_rect(self.profile_icon)
        switch_rect = self._widget_rect(self.switch_profile_button)
        play_rect = self._widget_rect(self.play_button)
        logs_rect = self._widget_rect(self.logs_button)
        actions_rect = (
            play_rect.united(logs_rect)
            if play_rect is not None and logs_rect is not None
            else (play_rect or logs_rect)
        )

        key = (
            w,
            h,
            dpr,
            self._rect_key(icon_rect),
            self._rect_key(switch_rect),
            self._rect_key(actions_rect),
        )
        if self._shadow_cache is not None and self._shadow_key == key:
            return self._shadow_cache

        img = QImage(
            max(1, ceil(w * dpr)),
            max(1, ceil(h * dpr)),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)

        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if icon_rect is not None:
            draw_edge_glow(p, QRectF(icon_rect), radius=theme.scaled_radius(theme.RADIUS_CARD),
                           spread=11.0, y_offset=0.0, max_alpha=32)
        if switch_rect is not None:
            draw_edge_glow(p, QRectF(switch_rect), radius=theme.scaled_radius(theme.RADIUS_BUTTON),
                           spread=8.0, y_offset=0.0, max_alpha=24)
        if actions_rect is not None:
            draw_edge_glow(p, QRectF(actions_rect), radius=theme.scaled_radius(10.0),
                           spread=11.0, y_offset=0.0, max_alpha=30)
        p.end()

        self._shadow_cache = img
        self._shadow_key = key
        return img

    def paintEvent(self, event) -> None:
        shadow = self._ensure_shadow_cache()
        if shadow is not None:
            painter = QPainter(self)
            painter.drawImage(0, 0, shadow)
            painter.end()
        super().paintEvent(event)
