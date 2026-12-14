"""Shared account access card and Minecraft skin head for launcher pages."""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme
from wisc.ui.components import GlassButton, GlassPanel, artwork_image, text_label
from wisc.ui.icons import bind_button_icon


def player_head(skin: QPixmap, size: int) -> QPixmap:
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
    radius = theme.scaled_radius(theme.RADIUS_BUTTON / 2)
    clip.addRoundedRect(QRectF(0.0, 0.0, float(size), float(size)), radius, radius)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, face)
    p.end()
    return rounded


class _LockedBadgeIcon(QWidget):
    """Large centered lock icon matching the update-prompt card style."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(96, 96)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        pen = QPen(QColor(theme.TEXT), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        shackle = QPainterPath()
        shackle.moveTo(cx - 12, cy - 4)
        shackle.lineTo(cx - 12, cy - 12)
        shackle.arcTo(QRectF(cx - 12, cy - 24, 24, 24), 180, -180)
        shackle.lineTo(cx + 12, cy - 4)
        painter.drawPath(shackle)

        body = QRectF(cx - 18, cy - 4, 36, 26)
        painter.drawRoundedRect(body, 6, 6)

        painter.setBrush(QColor(theme.TEXT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(cx - 3.2, cy + 5.5, 6.4, 6.4))


class AccountAccessView(QWidget):
    def __init__(self, title: str, hint: str):
        super().__init__()
        locked_root = QVBoxLayout(self)
        locked_root.setContentsMargins(0, 0, 0, 0)
        locked_root.setSpacing(0)
        locked_root.addStretch(1)

        locked_row = QHBoxLayout()
        locked_row.addStretch(1)

        locked_card = GlassPanel(radius=theme.RADIUS_PANEL)
        locked_card.setMaximumWidth(560)
        locked_card.setMinimumWidth(460)
        locked_layout = QVBoxLayout(locked_card)
        locked_layout.setContentsMargins(36, 36, 36, 34)
        locked_layout.setSpacing(14)

        self.badge = _LockedBadgeIcon(locked_card)
        locked_layout.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignHCenter)
        locked_layout.addSpacing(4)

        self.heading = text_label(title, theme.FONT_DIALOG_TITLE, bold=True)
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        locked_layout.addWidget(self.heading)

        self.description = text_label(hint, theme.FONT_BODY, muted=True)
        self.description.setWordWrap(True)
        self.description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        locked_layout.addWidget(self.description)

        locked_layout.addSpacing(10)

        locked_buttons = QHBoxLayout()
        locked_buttons.addStretch(1)
        self.action = GlassButton("Go to Accounts", accented=True)
        self.action.setFixedHeight(theme.BUTTON_HEIGHT)
        self.action.setMinimumWidth(180)
        self.action.setCursor(Qt.CursorShape.PointingHandCursor)
        bind_button_icon(self.action, "user-plus", size=theme.ICON_BTN)
        locked_buttons.addWidget(self.action)
        locked_buttons.addStretch(1)
        locked_layout.addLayout(locked_buttons)

        locked_row.addWidget(locked_card)
        locked_row.addStretch(1)
        locked_root.addLayout(locked_row)
        locked_root.addStretch(1)
