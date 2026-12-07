"""Non-blocking floating toast notifications for the PyQt6 launcher."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import time

from PyQt6.QtCore import (
    QEasingCurve, QEvent, QPointF, QPropertyAnimation, QRectF, QSize, QTimer, Qt, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget,
)

from wisc.core.credentials import redact_credentials
from wisc.ui import theme as theme
from wisc.ui.components import GlassButton, GlassPanel, paint_glass, reduced_motion, text_label
from wisc.ui.icons import ui_icon, ui_pixmap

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
class NotificationEntry:
    message: str
    kind: str
    title: str | None
    timestamp: float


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

    history_changed = pyqtSignal(object)

    _MAX_HISTORY = 100

    def __init__(self, parent: QWidget, accent: str = theme.DEFAULT_ACCENT):
        super().__init__(parent)
        self._accent = accent
        self._queue: deque[_ToastSpec] = deque()
        self._active: list[_ToastCard] = []
        self._history: list[NotificationEntry] = []
        self._bottom_offset = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def history(self) -> list[NotificationEntry]:
        return list(self._history)

    def clear_history(self) -> None:
        if not self._history:
            return
        self._history.clear()
        self.history_changed.emit([])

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
        self._history.insert(0, NotificationEntry(clean, kind, title, time.time()))
        if len(self._history) > self._MAX_HISTORY:
            del self._history[self._MAX_HISTORY:]
        self.history_changed.emit(list(self._history))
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


def _format_relative_time(timestamp: float) -> str:
    delta = max(0.0, time.time() - float(timestamp))
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


class _HistoryCard(_ToastPanel):
    """Notification entry card inside NotificationSidebar matching _ToastCard 1-to-1."""

    def __init__(self, entry: NotificationEntry, accent: str, parent: QWidget | None = None):
        accent_color = QColor(_KIND_COLORS.get(entry.kind, accent))
        super().__init__(accent_color, parent)
        self.setFixedWidth(TOAST_WIDTH)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(14, 10, 10, 10)
        outer.setSpacing(10)

        kind_icon_name = {
            "success": "check-circle",
            "warning": "alert-triangle",
            "error": "alert-circle",
        }.get(entry.kind, "info")
        icon_lbl = QLabel()
        icon_lbl.setPixmap(ui_pixmap(kind_icon_name, accent_color.name(), theme.ICON_MD))
        icon_lbl.setFixedSize(theme.ICON_MD, theme.ICON_MD)
        outer.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        time_lbl = text_label(_format_relative_time(entry.timestamp), theme.FONT_DETAIL, muted=True)
        if entry.title:
            title_lbl = text_label(entry.title, theme.FONT_DETAIL, bold=True)
            title_lbl.setWordWrap(True)
            top_row.addWidget(title_lbl, 1)
            top_row.addWidget(time_lbl, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            text_col.addLayout(top_row)

            body_lbl = text_label(entry.message, theme.FONT_DETAIL, muted=True)
            body_lbl.setWordWrap(True)
            text_col.addWidget(body_lbl)
        else:
            body_lbl = text_label(entry.message, theme.FONT_DETAIL, muted=False)
            body_lbl.setWordWrap(True)
            top_row.addWidget(body_lbl, 1)
            top_row.addWidget(time_lbl, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            text_col.addLayout(top_row)

        outer.addLayout(text_col, 1)


class _SidebarScrim(QWidget):
    """Translucent page tint behind NotificationSidebar that collapses it on click."""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._progress = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def set_progress(self, progress: float) -> None:
        self._progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        alpha = round(160 * self._progress)
        if alpha <= 0:
            return
        rect = QRectF(self.rect())
        if rect.width() <= 0.0 or rect.height() <= 0.0:
            return
        r = min(float(theme.scaled_radius(theme.RADIUS_CARD)), rect.width() * 0.5, rect.height() * 0.5)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if r > 0.0:
            path = QPainterPath()
            path.moveTo(r, 0.0)
            path.lineTo(rect.width(), 0.0)
            path.lineTo(rect.width(), rect.height())
            path.lineTo(0.0, rect.height())
            path.lineTo(0.0, r)
            path.arcTo(QRectF(0.0, 0.0, r * 2.0, r * 2.0), 180.0, -90.0)
            path.closeSubpath()
            painter.fillPath(path, QColor(0, 0, 0, alpha))
        else:
            painter.fillRect(rect, QColor(0, 0, 0, alpha))
        painter.end()


class NotificationSidebar(QWidget):
    """Right-side sliding glass sidebar displaying previous notifications."""

    opened_changed = pyqtSignal(bool)
    clear_requested = pyqtSignal()

    _SIDEBAR_WIDTH = TOAST_WIDTH + 24

    def __init__(self, parent: QWidget, accent: str = theme.DEFAULT_ACCENT):
        super().__init__(parent)
        self._accent = accent
        self._entries: list[NotificationEntry] = []
        self._opened = False
        self._slide = 0.0
        self._scrim = _SidebarScrim(parent)
        self._scrim.clicked.connect(self.close_sidebar)

        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_slide_step)
        self._anim.finished.connect(self._on_slide_finished)

        self.setProperty("insetGlassControls", True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(60)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 12, 12, 12)
        header_layout.setSpacing(8)

        title = text_label("Notifications", theme.FONT_ROW_TITLE, bold=True)
        header_layout.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        header_layout.addStretch(1)

        self.clear_button = GlassButton("")
        self.clear_button.setFixedSize(36, 36)
        self.clear_button.setIcon(ui_icon("trash", theme.TEXT, 16))
        self.clear_button.setIconSize(QSize(16, 16))
        self.clear_button.setToolTip("Clear notifications")
        self.clear_button.setAccessibleName("Clear notifications")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self.clear_requested.emit)
        header_layout.addWidget(self.clear_button)
        layout.addWidget(header)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: rgba(255, 255, 255, {theme.GLASS_BORDER_ALPHA}); border: none;")
        layout.addWidget(divider)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setStyleSheet("background: transparent;")

        self._list_host = QWidget()
        self._list_host.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(12, 12, 12, 16)
        self._list_layout.setSpacing(8)

        self._empty_label = text_label("No notifications yet", theme.FONT_DETAIL, muted=True)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setStyleSheet("padding: 24px 12px; background: transparent;")
        self._list_layout.addWidget(self._empty_label)
        self._list_layout.addStretch(1)

        self._scroll.setWidget(self._list_host)
        layout.addWidget(self._scroll, 1)

        parent.installEventFilter(self)
        self.hide()
        self._position_sidebar()

    def is_opened(self) -> bool:
        return self._opened

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        self._rebuild_list()

    def sync_appearance(self) -> None:
        self.update()

    def set_notifications(self, entries: list[NotificationEntry]) -> None:
        self._entries = list(entries)
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        while self._list_layout.count() > 2:
            item = self._list_layout.takeAt(1)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        has_entries = bool(self._entries)
        self._empty_label.setVisible(not has_entries)
        self.clear_button.setVisible(has_entries)
        for index, entry in enumerate(self._entries):
            card = _HistoryCard(entry, self._accent, self._list_host)
            self._list_layout.insertWidget(index + 1, card)

    def _position_sidebar(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self._scrim.setGeometry(0, 0, parent.width(), parent.height())
        self._scrim.set_progress(self._slide)
        w = min(self._SIDEBAR_WIDTH, max(260, parent.width() - 32))
        x = round(parent.width() - w * self._slide)
        self.setGeometry(x, 0, w, parent.height())
        if self.isVisible():
            self._scrim.raise_()
            self.raise_()

    def _on_slide_step(self, value: object) -> None:
        self._slide = float(value)
        self._position_sidebar()

    def _on_slide_finished(self) -> None:
        if not self._opened:
            self._scrim.hide()
            self.hide()

    def open_sidebar(self) -> None:
        if self._opened:
            return
        self._opened = True
        self.opened_changed.emit(True)
        self._rebuild_list()
        self._position_sidebar()
        self._scrim.show()
        self._scrim.raise_()
        self.show()
        self.raise_()
        if reduced_motion(self) or not self.parentWidget().isVisible():
            self._anim.stop()
            self._slide = 1.0
            self._position_sidebar()
            return
        self._anim.stop()
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(self._slide)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def close_sidebar(self) -> None:
        if not self._opened:
            return
        self._opened = False
        self.opened_changed.emit(False)
        if reduced_motion(self) or not self.isVisible():
            self._anim.stop()
            self._slide = 0.0
            self._scrim.set_progress(0.0)
            self._scrim.hide()
            self.hide()
            return
        self._anim.stop()
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.setStartValue(self._slide)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def toggle(self) -> None:
        if self._opened:
            self.close_sidebar()
        else:
            self.open_sidebar()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._position_sidebar()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        rect = QRectF(self.rect())
        if rect.width() <= 0.0 or rect.height() <= 0.0:
            return
        painter = QPainter(self)
        paint_glass(self, painter, radius=0.0, opacity=theme.GLASS_OPACITY, bounds=rect, border=False)
        if theme.BORDER_WIDTH > 0.0:
            inset = theme.BORDER_WIDTH * 0.5
            painter.setPen(QPen(theme.glass_border_color(), theme.BORDER_WIDTH))
            painter.drawLine(QPointF(inset, 0.0), QPointF(inset, rect.height()))
        painter.end()
