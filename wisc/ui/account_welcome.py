"""Account choices beside a locally animated lakeside scene."""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QMovie, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme
from wisc.ui.components import (
    GlassLineEdit,
    draw_cover,
    find_artwork_background,
    paint_glass_border,
    reduced_motion,
    text_label,
)


class ProviderBadge(QWidget):
    """Use the local provider marks without applying the UI icon tint."""

    _icons = {"wisc": "wisc_mark.png", "ely": "ely.ico", "offline": "icon_blocks/grass_block.png"}

    def __init__(self, kind: str, size: int):
        super().__init__()
        self.setFixedSize(size, size)
        self._kind = kind
        self._mark = QPixmap(str(ASSETS_DIR / "icons" / self._icons[kind]))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = theme.scaled_radius(self.width() / 4)
        path = QPainterPath()
        path.addRoundedRect(bounds, radius, radius)
        painter.save()
        painter.setClipPath(path)
        if self._kind == "wisc":
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            dark = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
            dark.setColorAt(0.0, QColor("#111316"))
            dark.setColorAt(1.0, QColor("#242629"))
            painter.fillRect(bounds, dark)
            mark_height = bounds.height() * 0.72
            mark_width = mark_height * self._mark.width() / max(1, self._mark.height())
            mark_bounds = QRectF(bounds.center().x() - mark_width / 2,
                                 bounds.center().y() - mark_height / 2,
                                 mark_width, mark_height)
            mark = self._mark.scaled(
                max(1, round(mark_width * self.devicePixelRatioF())),
                max(1, round(mark_height * self.devicePixelRatioF())),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawPixmap(mark_bounds, mark, QRectF(mark.rect()))
        else:
            painter.drawPixmap(bounds, self._mark, QRectF(self._mark.rect()))
        painter.restore()
        if self._kind == "wisc" and theme.BORDER_WIDTH > 0:
            painter.setPen(QPen(theme.glass_border_color(), theme.BORDER_WIDTH))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bounds, radius, radius)


def account_field(field: GlassLineEdit, label: str) -> QWidget:
    """Keep the field name readable after a value has been entered."""
    group = QWidget()
    column = QVBoxLayout(group)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(5)
    caption = text_label(label, theme.FONT_LABEL, bold=True)
    caption.setBuddy(field)
    field.setAccessibleName(label)
    field.setFixedHeight(theme.BUTTON_HEIGHT)
    field.setFont(theme.ui_font(theme.FONT_LABEL))
    column.addWidget(caption)
    column.addWidget(field)
    return group


class _AmbientScene(QWidget):
    """Stream the local GIF only while the picker is visible."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAccessibleName("Cherry blossoms drifting over a lakeside cabin")
        animation_path = ASSETS_DIR / "accounts" / "cherry-lake.gif"
        self._movie = QMovie(str(animation_path), b"gif", self)
        self._movie.frameChanged.connect(lambda _: self.update())
        self._movie.jumpToFrame(0)
        self._background = None

    @property
    def animation(self) -> QMovie:
        return self._movie

    def _sync_motion(self) -> None:
        if not self.isVisible() or reduced_motion(self):
            self._movie.stop()
        elif self._movie.state() != QMovie.MovieState.Running:
            self._movie.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._background = find_artwork_background(self)
        if self._background is not None:
            self._background.reduce_motion_changed.connect(self._sync_motion)
        self._sync_motion()

    def hideEvent(self, event) -> None:
        if self._background is not None:
            self._background.reduce_motion_changed.disconnect(self._sync_motion)
            self._background = None
        self._movie.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        radius = theme.scaled_radius(theme.RADIUS_PANEL)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, radius, radius)
        painter.setClipPath(clip)

        draw_cover(painter, self._movie.currentPixmap(), bounds)

        scrim = QLinearGradient(0.0, bounds.height() * 0.62, 0.0, bounds.height())
        scrim.setColorAt(0.0, QColor(11, 13, 10, 0))
        scrim.setColorAt(1.0, QColor(11, 13, 10, 145))
        painter.fillRect(bounds, scrim)
        paint_glass_border(painter, bounds, radius)


class AccountWelcome(QWidget):
    """Open split layout with account choices beside the ambient scene."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("accountWelcome")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(0)
        layout.addStretch()

        choices = QWidget()
        choices.setMaximumWidth(504)
        left = QVBoxLayout(choices)
        left.setContentsMargins(0, 12, 0, 12)
        left.setSpacing(0)
        left.addStretch(1)

        left.addWidget(text_label("How would you like to play?", theme.FONT_PAGE_TITLE, bold=True))
        left.addSpacing(20)
        self._providers = QVBoxLayout()
        self._providers.setSpacing(10)
        left.addLayout(self._providers)
        left.addStretch(1)
        layout.addWidget(choices, 10)

        self._art = _AmbientScene()
        self._art.setMaximumSize(540, 560)
        layout.addWidget(self._art, 11)
        layout.addStretch()

    def add_provider(self, button: QWidget) -> None:
        self._providers.addWidget(button)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        show_scene = self.width() >= 780 and self._art.animation.isValid()
        self.layout().setSpacing(44 if show_scene else 0)
        self._art.setVisible(show_scene)

