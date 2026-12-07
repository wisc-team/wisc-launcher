"""Non-blocking floating toast notifications for the PyQt6 launcher."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from PyQt6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)

from wisc.core.credentials import redact_credentials
from wisc.ui import theme as theme
from wisc.ui.components import GlassButton, GlassPanel, text_label
from wisc.ui.icons import ui_pixmap

MAX_VISIBLE_TOASTS = 4
TOAST_WIDTH = 340
TOAST_SHADOW_PAD_X = 8
TOAST_SHADOW_PAD_TOP = 4
TOAST_SHADOW_PAD_BOTTOM = 12
TOAST_MARGIN = 18
TOAST_GAP = 4

_KIND_COLORS = {
    "success": "#68d391",
    "warning": "#f6ad55",
    "error": "#fc8181",
}


@dataclass(frozen=True)
class _ToastSpec:
    message: str
    kind: str
    title: str | None
    duration_ms: int


class _ToastPanel(GlassPanel):
    def __init__(self, accent_color: QColor, parent: QWidget):
        super().__init__(parent, radius=theme.RADIUS_BUTTON, opacity=0.92)
        self._accent_color = accent_color

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._accent_color)
        painter.drawRoundedRect(0, 6, 3, max(8, self.height() - 12), 1.5, 1.5)


class _ToastCard(QWidget):
    dismissed = pyqtSignal(object)

    def __init__(self, spec: _ToastSpec, accent: str, parent: QWidget):
        super().__init__(parent)
        accent_color = QColor(_KIND_COLORS.get(spec.kind, accent))
        self.setFixedWidth(TOAST_WIDTH + TOAST_SHADOW_PAD_X * 2)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        shell = QVBoxLayout(self)
        shell.setContentsMargins(TOAST_SHADOW_PAD_X, TOAST_SHADOW_PAD_TOP, TOAST_SHADOW_PAD_X, TOAST_SHADOW_PAD_BOTTOM)
        shell.setSpacing(0)

        panel = _ToastPanel(accent_color, self)
        shell.addWidget(panel)

        outer = QHBoxLayout(panel)
        outer.setContentsMargins(14, 10, 10, 10)
        outer.setSpacing(10)

        kind_icon_name = {
            "success": "check-circle",
            "warning": "alert-triangle",
            "error": "alert-circle",
        }.get(spec.kind, "info")
        icon_lbl = QLabel()
        icon_lbl.setPixmap(ui_pixmap(kind_icon_name, accent_color.name(), theme.ICON_MD))
        icon_lbl.setFixedSize(theme.ICON_MD, theme.ICON_MD)
        icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        outer.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        if spec.title:
            title_lbl = text_label(spec.title, theme.FONT_DETAIL, bold=True)
            title_lbl.setWordWrap(True)
            title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            text_col.addWidget(title_lbl)
        body_lbl = text_label(spec.message, theme.FONT_DETAIL, muted=bool(spec.title))
        body_lbl.setWordWrap(True)
        body_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text_col.addWidget(body_lbl)
        outer.addLayout(text_col, 1)

        close_btn = GlassButton("", radius=theme.RADIUS_BUTTON, opacity=theme.GLASS_OPACITY)
        close_btn.setFixedSize(24, 24)
        close_btn.setIconSize(QSize(12, 12))
        close_btn.setIcon(self._close_icon())
        close_btn.setStyleSheet("padding: 0;")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Dismiss")
        close_btn.setAccessibleName("Dismiss")
        close_btn.clicked.connect(self._close)
        outer.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)

        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._close)
        if spec.duration_ms > 0:
            self._timer.start(spec.duration_ms)
        self._closing = False

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        left = TOAST_SHADOW_PAD_X
        top = TOAST_SHADOW_PAD_TOP
        width = max(0, self.width() - TOAST_SHADOW_PAD_X * 2)
        height = max(0, self.height() - TOAST_SHADOW_PAD_TOP - TOAST_SHADOW_PAD_BOTTOM)
        base_radius = float(theme.scaled_radius(theme.RADIUS_BUTTON))
        for spread, y_off, alpha in ((6, 5, 22), (4, 4, 36), (2, 2, 54), (1, 1, 72)):
            painter.setBrush(QColor(0, 0, 0, alpha))
            rect = QRectF(left - spread * 0.6, top + y_off - spread * 0.3, width + spread * 1.2, height + spread * 0.9)
            painter.drawRoundedRect(rect, base_radius + spread * 0.5, base_radius + spread * 0.5)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._close()
            event.accept()
            return
        super().mousePressEvent(event)

    @staticmethod
    def _close_icon() -> QIcon:
        pm = QPixmap(24, 24)
        pm.setDevicePixelRatio(2.0)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.TEXT), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(3.0, 3.0), QPointF(9.0, 9.0))
        p.drawLine(QPointF(9.0, 3.0), QPointF(3.0, 9.0))
        p.end()
        return QIcon(pm)

    def _close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._timer.stop()
        self._anim.stop()
        self._anim.setDuration(140)
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(lambda: self.dismissed.emit(self))
        self._anim.start()


class ToastHost(QWidget):
    """Manages stacked toast notifications anchored to the bottom-right of a parent widget."""

    def __init__(self, parent: QWidget, accent: str = theme.DEFAULT_ACCENT):
        super().__init__(parent)
        self._accent = accent
        self._queue: deque[_ToastSpec] = deque()
        self._active: list[_ToastCard] = []
        self._bottom_offset = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_accent(self, accent: str) -> None:
        self._accent = accent

    def set_bottom_offset(self, offset: int) -> None:
        self._bottom_offset = max(0, int(offset))
        self.reposition()

    def show_toast(
        self,
        message: str,
        kind: str = "info",
        title: str | None = None,
        *,
        duration_ms: int = 4200,
    ) -> None:
        clean = redact_credentials(str(message or "")).strip()
        if not clean:
            return
        self._queue.append(_ToastSpec(clean, kind, title, duration_ms))
        self._drain()

    def clear(self) -> None:
        self._queue.clear()
        for card in list(self._active):
            card.hide()
            card.deleteLater()
        self._active.clear()
        self.hide()

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None or not self._active:
            return
        right = parent.width() - TOAST_MARGIN + TOAST_SHADOW_PAD_X
        y = parent.height() - TOAST_MARGIN - self._bottom_offset + TOAST_SHADOW_PAD_BOTTOM
        card_width = TOAST_WIDTH + TOAST_SHADOW_PAD_X * 2
        for card in reversed(self._active):
            card.adjustSize()
            h = card.sizeHint().height()
            y -= h
            card.setGeometry(max(TOAST_MARGIN - TOAST_SHADOW_PAD_X, right - card_width), max(TOAST_MARGIN, y), card_width, h)
            card.raise_()
            y -= TOAST_GAP

    def _drain(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        while self._queue and len(self._active) < MAX_VISIBLE_TOASTS:
            spec = self._queue.popleft()
            card = _ToastCard(spec, self._accent, parent)
            card.dismissed.connect(self._on_dismissed)
            card.show()
            self._active.append(card)
        self.reposition()

    def _on_dismissed(self, card: _ToastCard) -> None:
        if card in self._active:
            self._active.remove(card)
        card.hide()
        card.deleteLater()
        self._drain()
        self.reposition()
