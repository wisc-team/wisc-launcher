"""Window-owned progress shared by Qt pages; updates run on the GUI thread."""

from dataclasses import dataclass
import re

from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QPoint, QRectF, QSignalBlocker, QSize, Qt, QTimer, QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QCursor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea, QVBoxLayout,
    QWidget,
)

from wisc.ui import theme as theme
from wisc.ui.components import (
    ElidedLabel, draw_edge_glow, find_artwork_background, paint_glass, paint_glass_control, reduced_motion,
)
from wisc.ui.icons import ui_icon, ui_pixmap
from wisc.ui.theme import DIVIDER_STYLESHEET, MUTED, SURFACE, TEXT, ui_font


@dataclass(frozen=True)
class _Operation:
    label: str
    value: int | None
    detail: str
    cancelable: bool | None
    priority: int
    show_text: bool


class _SplitTextProgressBar(QProgressBar):
    """Progress bar with smooth value glide, rounded clipping, shimmer, and split-contrast text."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._label_text = ""
        self._chunk_color = QColor("#D9822B")
        self._chunk_text_color = QColor("#171C14")
        self._display_value = 0.0
        self._busy_pos = 0.0
        self._busy_forward = True
        self._shimmer_pos = -0.35

        self._value_anim = QVariantAnimation(self)
        self._value_anim.setDuration(140)
        self._value_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._value_anim.valueChanged.connect(self._on_value_step)

        self._busy_anim = QVariantAnimation(self)
        self._busy_anim.setDuration(1100)
        self._busy_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._busy_anim.setStartValue(0.0)
        self._busy_anim.setEndValue(1.0)
        self._busy_anim.valueChanged.connect(self._on_busy_step)
        self._busy_anim.finished.connect(self._on_busy_finished)

        self._shimmer_anim = QVariantAnimation(self)
        self._shimmer_anim.setDuration(1600)
        self._shimmer_anim.setStartValue(-0.35)
        self._shimmer_anim.setEndValue(1.35)
        self._shimmer_anim.setLoopCount(-1)
        self._shimmer_anim.valueChanged.connect(self._on_shimmer_step)
        self.setTextVisible(False)

    def _on_value_step(self, value: object) -> None:
        self._display_value = float(value)
        self.update()

    def _on_shimmer_step(self, value: object) -> None:
        self._shimmer_pos = float(value)
        self.update()

    def _on_busy_step(self, value: object) -> None:
        self._busy_pos = float(value)
        self.update()

    def _on_busy_finished(self) -> None:
        if self.maximum() == 0 and self.minimum() == 0 and self.isVisible():
            self._busy_forward = not self._busy_forward
            self._busy_anim.setStartValue(0.0 if self._busy_forward else 1.0)
            self._busy_anim.setEndValue(1.0 if self._busy_forward else 0.0)
            self._busy_anim.start()

    def setValue(self, value: int) -> None:
        prev = self.value()
        super().setValue(value)
        target = float(self.value())
        if not self.isVisible() or abs(target - self._display_value) < 0.5 or target < prev:
            self._value_anim.stop()
            self._display_value = target
            self.update()
            return
        self._value_anim.stop()
        self._value_anim.setStartValue(self._display_value)
        self._value_anim.setEndValue(target)
        self._value_anim.start()

    def setRange(self, minimum: int, maximum: int) -> None:
        super().setRange(minimum, maximum)
        if minimum == 0 and maximum == 0:
            self._value_anim.stop()
            if self.isVisible() and self._busy_anim.state() != QAbstractAnimation.State.Running:
                self._busy_forward = True
                self._busy_anim.setStartValue(0.0)
                self._busy_anim.setEndValue(1.0)
                self._busy_anim.start()
        else:
            self._busy_anim.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._shimmer_anim.state() != QAbstractAnimation.State.Running:
            self._shimmer_anim.start()
        if self.minimum() == 0 and self.maximum() == 0 and self._busy_anim.state() != QAbstractAnimation.State.Running:
            self._busy_anim.start()

    def hideEvent(self, event) -> None:
        self._value_anim.stop()
        self._busy_anim.stop()
        self._shimmer_anim.stop()
        super().hideEvent(event)

    def set_label_text(self, text: str) -> None:
        if self._label_text != text:
            self._label_text = text
            self.update()

    def label_text(self) -> str:
        return self._label_text

    def set_chunk_colors(self, fill: str | QColor, text: str | QColor) -> None:
        fill_c, text_c = QColor(fill), QColor(text)
        if self._chunk_color != fill_c or self._chunk_text_color != text_c:
            self._chunk_color = fill_c
            self._chunk_text_color = text_c
            self.update()

    def _draw_split_text(self, painter: QPainter, rect: QRectF, elided: str, chunk_left: float, chunk_right: float) -> None:
        if chunk_left > 0.5:
            painter.save()
            painter.setClipRect(QRectF(0.0, 0.0, chunk_left, rect.height()))
            painter.setPen(QColor(TEXT))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
            painter.restore()
        if chunk_right > chunk_left + 0.5:
            painter.save()
            painter.setClipRect(QRectF(chunk_left, 0.0, chunk_right - chunk_left, rect.height()))
            painter.setPen(self._chunk_text_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
            painter.restore()
        if chunk_right < rect.width() - 0.5:
            painter.save()
            painter.setClipRect(QRectF(chunk_right, 0.0, rect.width() - chunk_right, rect.height()))
            painter.setPen(QColor(TEXT))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
            painter.restore()

    def paintEvent(self, event) -> None:
        rect = QRectF(self.rect())
        if rect.width() <= 0 or rect.height() <= 0:
            return
        radius = min(3.0 if self.property("thin") else float(theme.scaled_radius(6.0)), rect.height() / 2.0)
        span = self.maximum() - self.minimum()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 14))
        painter.drawRect(rect)

        if span > 0:
            ratio = max(0.0, min(1.0, (self._display_value - self.minimum()) / float(span)))
            chunk_left, chunk_right = 0.0, rect.width() * ratio
        else:
            chunk_w = max(40.0, rect.width() * 0.32)
            chunk_left = (rect.width() - chunk_w) * self._busy_pos
            chunk_right = chunk_left + chunk_w

        chunk_w = chunk_right - chunk_left
        if chunk_w > 0.5:
            chunk_rect = QRectF(chunk_left, 0.0, chunk_w, rect.height())
            painter.setBrush(self._chunk_color)
            if span > 0:
                painter.drawRoundedRect(chunk_rect, min(radius, chunk_w / 2.0), radius)
            else:
                painter.drawRoundedRect(chunk_rect, radius, radius)

            # Subtle sweeping shimmer gradient over the filled chunk.
            shimmer_center = rect.width() * self._shimmer_pos
            shimmer_half = max(48.0, rect.width() * 0.16)
            grad = QLinearGradient(shimmer_center - shimmer_half, 0.0, shimmer_center + shimmer_half, 0.0)
            grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            grad.setColorAt(0.5, QColor(255, 255, 255, 44))
            grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(grad)
            painter.drawRect(chunk_rect)

        if not self.property("thin") and theme.BORDER_WIDTH > 0.0:
            inset = theme.BORDER_WIDTH * 0.5
            painter.setClipping(False)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(theme.glass_border_color(), theme.BORDER_WIDTH))
            painter.drawRoundedRect(
                rect.adjusted(inset, inset, -inset, -inset),
                max(0.0, radius - inset),
                max(0.0, radius - inset),
            )
            painter.setClipPath(clip)

        if self._label_text:
            painter.setClipping(False)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            painter.setFont(self.font())
            elided = painter.fontMetrics().elidedText(
                self._label_text,
                Qt.TextElideMode.ElideMiddle,
                max(0, self.width() - 16),
            )
            self._draw_split_text(painter, rect, elided, chunk_left, chunk_right)


class ProgressHost(QWidget):
    """Auto-hiding bottom progress overlay that never shifts page layout."""

    cancel_requested = pyqtSignal(str)
    active_changed = pyqtSignal(bool)
    bottom_inset_changed = pyqtSignal(int)
    operations_changed = pyqtSignal(object, object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._operations: dict[str, _Operation] = {}
        self._current_source: str | None = None
        self._active = False
        self._legacy_bar_enabled = False
        self._thin = True
        self._reveal = 0.0
        self._bottom_inset = 0
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_reveal_step)
        self._anim.finished.connect(self._on_reveal_finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.PAGE_MARGINS[0], 6, theme.PAGE_MARGINS[2], 8)
        layout.setSpacing(0)
        self.bar = _SplitTextProgressBar()
        self.bar.setAccessibleName("Launcher progress")
        self.bar.setFont(ui_font(theme.FONT_DETAIL))
        self.bar.setProperty("thin", True)
        self.bar.setFixedHeight(6)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        layout.addWidget(self.bar)
        if parent is not None:
            parent.installEventFilter(self)
            self.hide()

    def set_legacy_bar_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._legacy_bar_enabled == enabled:
            return
        self._legacy_bar_enabled = enabled
        if not enabled:
            self._set_active(False)
        else:
            self._render()

    def legacy_bar_enabled(self) -> bool:
        return self._legacy_bar_enabled

    def apply_theme(self, colors: dict[str, str]) -> None:
        self.bar.set_chunk_colors(colors["btn_primary"], colors["btn_primary_text"])

    def _set_thin(self, thin: bool) -> None:
        if self._thin == thin:
            return
        self._thin = thin
        self.bar.setProperty("thin", thin)
        self.bar.setFixedHeight(6 if thin else 20)
        style = self.bar.style()
        if style is not None:
            style.unpolish(self.bar)
            style.polish(self.bar)
        self._position_overlay()

    def _position_overlay(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        height = self.sizeHint().height()
        offset = round((1.0 - self._reveal) * (height + 6))
        self.setGeometry(0, parent.height() - height + offset, parent.width(), height)
        if self.isVisible():
            self.raise_()
        inset = max(0, height - offset)
        if self._bottom_inset != inset:
            self._bottom_inset = inset
            self.bottom_inset_changed.emit(inset)

    def _on_reveal_step(self, value: object) -> None:
        self._reveal = float(value)
        self._position_overlay()

    def _on_reveal_finished(self) -> None:
        if not self._active:
            if self.parentWidget() is not None:
                self.hide()
            self.bar.set_label_text("")
            self._set_thin(True)
            self.bar.setRange(0, 1000)
            self.bar.setValue(0)

    def finish_transition(self) -> None:
        self._anim.stop()
        self._on_reveal_step(float(self._active))
        self._on_reveal_finished()

    def _set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self.active_changed.emit(active)
        parent = self.parentWidget()
        if parent is None:
            self.finish_transition()
            return
        if active:
            self._position_overlay()
            self.show()
            self.raise_()
        target = float(active)
        if not parent.isVisible() or reduced_motion(self) or self._reveal == target:
            self.finish_transition()
            return
        self._anim.stop()
        with QSignalBlocker(self._anim):
            self._anim.setDuration(200 if active else 180)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic if active else QEasingCurve.Type.InCubic)
            self._anim.setStartValue(self._reveal)
            self._anim.setEndValue(target)
        self._anim.start()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._position_overlay()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        source = find_artwork_background(self)
        if source is not None:
            painter = QPainter(self)
            origin = source.mapFromGlobal(self.mapToGlobal(QPoint(0, 0)))
            painter.translate(-origin.x(), -origin.y())
            source.paint_artwork(painter, frosted=True)
            painter.end()
        super().paintEvent(event)

    def set_operation(self, source: str, label: str | None, value: int | None = None, *,
                      detail: str = "", cancelable: bool | None = None,
                      priority: int = 40, show_text: bool = True) -> None:
        """Update a source's 0–1000 progress, or remove it with an empty label."""
        if label:
            value = None if value is None else max(0, min(1000, value))
            self._operations[source] = _Operation(label, value, detail, cancelable, priority, show_text)
        else:
            self._operations.pop(source, None)
        self._render()

    def _cancel(self) -> None:
        if self._current_source is None:
            return
        operation = self._operations.get(self._current_source)
        if operation is not None and operation.cancelable:
            self.cancel_requested.emit(self._current_source)

    def _ordered_operations(self) -> list[tuple[str, _Operation]]:
        # Highest priority first; later starts win equal priorities.
        ordered_keys = sorted(
            reversed(list(self._operations.keys())),
            key=lambda key: self._operations[key].priority,
            reverse=True,
        )
        return [(key, self._operations[key]) for key in ordered_keys]

    def _render(self) -> None:
        if not self._operations:
            self._current_source = None
            self.operations_changed.emit([], None)
            # Keep the progress strip intact until it has slid out of view.
            self._set_active(False)
            return
        ordered = self._ordered_operations()
        self._current_source = ordered[0][0]
        self.operations_changed.emit(ordered, self._current_source)
        if not self._legacy_bar_enabled:
            self._set_active(False)
            return
        operation = self._operations[self._current_source]
        parts: list[str] = []
        if operation.show_text and operation.label:
            parts.append(operation.label)
            if operation.value is not None:
                parts.append(f"{operation.value / 10:.0f}%")
            if operation.detail:
                parts.append(operation.detail)
            if len(self._operations) > 1:
                parts.append(f"+{len(self._operations) - 1} more")
        text = " \u00b7 ".join(parts)
        self.bar.set_label_text(text)
        self._set_thin(not bool(text))
        self.bar.setRange(0, 0 if operation.value is None else 1000)
        if operation.value is not None:
            self.bar.setValue(operation.value)
        self._set_active(True)


class _MiniProgressBar(QWidget):
    """Compact pill progress bar for the titlebar viewer button and process popup."""

    def __init__(self, parent: QWidget | None = None, *, height: int = 4):
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._value: int | None = 0
        self._display_value = 0.0
        self._busy_pos = 0.0
        self._busy_forward = True
        self._fill_color = QColor(TEXT)
        self._track_color = QColor(255, 255, 255, 34)

        self._value_anim = QVariantAnimation(self)
        self._value_anim.setDuration(140)
        self._value_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._value_anim.valueChanged.connect(self._on_value_step)

        self._busy_anim = QVariantAnimation(self)
        self._busy_anim.setDuration(1100)
        self._busy_anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._busy_anim.setStartValue(0.0)
        self._busy_anim.setEndValue(1.0)
        self._busy_anim.valueChanged.connect(self._on_busy_step)
        self._busy_anim.finished.connect(self._on_busy_finished)

    def set_accent(self, accent: str) -> None:
        color = QColor(accent)
        if color.isValid() and self._fill_color != color:
            self._fill_color = color
            self.update()

    def _on_value_step(self, value: object) -> None:
        self._display_value = float(value)
        self.update()

    def _on_busy_step(self, value: object) -> None:
        self._busy_pos = float(value)
        self.update()

    def _on_busy_finished(self) -> None:
        if self._value is None and self.isVisible() and not reduced_motion(self):
            self._busy_forward = not self._busy_forward
            self._busy_anim.setStartValue(0.0 if self._busy_forward else 1.0)
            self._busy_anim.setEndValue(1.0 if self._busy_forward else 0.0)
            self._busy_anim.start()

    def set_progress(self, value: int | None) -> None:
        if value is None:
            if self._value is not None:
                self._value = None
                self._value_anim.stop()
                if self.isVisible() and not reduced_motion(self) and self._busy_anim.state() != QAbstractAnimation.State.Running:
                    self._busy_forward = True
                    self._busy_anim.setStartValue(0.0)
                    self._busy_anim.setEndValue(1.0)
                    self._busy_anim.start()
                self.update()
            return
        clamped = max(0, min(1000, int(value)))
        prev = self._value
        self._value = clamped
        self._busy_anim.stop()
        target = float(clamped)
        if not self.isVisible() or reduced_motion(self) or prev is None or abs(target - self._display_value) < 1.0 or clamped < prev:
            self._value_anim.stop()
            self._display_value = target
            self.update()
            return
        self._value_anim.stop()
        self._value_anim.setStartValue(self._display_value)
        self._value_anim.setEndValue(target)
        self._value_anim.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._value is None and not reduced_motion(self) and self._busy_anim.state() != QAbstractAnimation.State.Running:
            self._busy_anim.start()

    def hideEvent(self, event) -> None:
        self._value_anim.stop()
        self._busy_anim.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        rect = QRectF(self.rect())
        if rect.width() <= 0.0 or rect.height() <= 0.0:
            return
        radius = rect.height() * 0.5
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track_color)
        painter.drawRoundedRect(rect, radius, radius)

        if self._value is not None:
            ratio = max(0.0, min(1.0, self._display_value / 1000.0))
            fill_w = max(rect.height(), rect.width() * ratio) if ratio > 0.0 or self._value == 0 else 0.0
            fill_rect = QRectF(0.0, 0.0, min(rect.width(), fill_w), rect.height())
        else:
            pill_w = min(rect.width(), max(rect.height() * 3.0, rect.width() * 0.30))
            left = (rect.width() - pill_w) * (0.5 if reduced_motion(self) else self._busy_pos)
            fill_rect = QRectF(left, 0.0, pill_w, rect.height())

        if fill_rect.width() > 0.5:
            painter.setBrush(self._fill_color)
            painter.drawRoundedRect(fill_rect, radius, radius)


class _ActivitySpinner(QWidget):
    """Minimal rotating arc indicator for active processes in the popup."""

    def __init__(self, parent: QWidget | None = None, size: int = 18):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0.0
        self._accent = QColor(theme.DEFAULT_ACCENT)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(950)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(360.0)
        self._anim.setLoopCount(-1)
        self._anim.valueChanged.connect(self._on_step)

    def set_accent(self, accent: str) -> None:
        color = QColor(accent)
        if color.isValid() and self._accent != color:
            self._accent = color
            self.update()

    def _on_step(self, value: object) -> None:
        self._angle = float(value)
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not reduced_motion(self) and self._anim.state() != QAbstractAnimation.State.Running:
            self._anim.start()

    def hideEvent(self, event) -> None:
        self._anim.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        rect = QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5)
        if rect.width() <= 0.0 or rect.height() <= 0.0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 24), 2.0))
        painter.drawEllipse(rect)

        pen = QPen(self._accent, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        start = int(round((90.0 - self._angle) * 16.0))
        painter.drawArc(rect, start, -250 * 16)


_HASH_RE = re.compile(r"\b[0-9a-f]{16,}\b", re.IGNORECASE)
_TRAILING_PCT_RE = re.compile(r"\s*[\u2022\u00b7\-]\s*\d{1,3}%\s*$")


def _format_process_text(source: str, operation: _Operation) -> tuple[str, str]:
    """Return a concise, human-friendly (title, detail) pair for a process row."""
    raw_label = (operation.label or "").strip()
    detail = (operation.detail or "").strip()

    if not raw_label:
        defaults = {
            "home": "Installing Minecraft",
            "content": "Downloading content",
            "update": "Updating Wisc",
            "options-java": "Installing Java",
            "navigation": "Opening page",
            "content-loading": "Loading catalog",
            "skins": "Updating skin",
        }
        return defaults.get(source, "Working..."), detail or "In progress..."

    if _HASH_RE.search(raw_label):
        title = "Downloading assets" if source == "home" else "Downloading files"
        return title, detail or "In progress..."

    cleaned = _TRAILING_PCT_RE.sub("", raw_label).strip().rstrip(".")
    # Extract parenthesized count like "(12 / 400)" into detail when detail is empty.
    count_match = re.search(r"\s*\((\d[\d,]*\s*/\s*\d[\d,]*)\)\s*$", cleaned)
    if count_match:
        if not detail:
            detail = count_match.group(1)
        cleaned = cleaned[:count_match.start()].strip()

    if source == "navigation" and cleaned:
        cleaned = f"Opening {cleaned}"
    elif source == "content-loading":
        cleaned = "Loading catalog"
    elif source == "update" and cleaned.lower().startswith("downloading"):
        cleaned = "Downloading update"

    return cleaned or "Working...", detail or "In progress..."


class _ProcessRow(QWidget):
    """Single active process row inside ProgressViewerPopup."""

    cancel_requested = pyqtSignal(str)

    def __init__(self, source: str, operation: _Operation, parent: QWidget | None = None):
        super().__init__(parent)
        self.source = source
        self._cancelable = bool(operation.cancelable)

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 12)
        root.setSpacing(12)

        self.spinner = _ActivitySpinner(self, size=18)
        root.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignVCenter)

        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.title_label = ElidedLabel()
        self.title_label.setFont(ui_font(theme.FONT_BODY, bold=True))
        self.title_label.setStyleSheet(f"color: {TEXT}; background: transparent;")
        top_row.addWidget(self.title_label, 1)

        self.percent_label = QLabel()
        self.percent_label.setFont(ui_font(theme.FONT_DETAIL))
        self.percent_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        top_row.addWidget(self.percent_label, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.cancel_button = QPushButton()
        self.cancel_button.setFixedSize(20, 20)
        self.cancel_button.setIcon(ui_icon("close", MUTED, 12))
        self.cancel_button.setIconSize(QSize(12, 12))
        self.cancel_button.setToolTip("Cancel")
        self.cancel_button.setAccessibleName("Cancel")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_button.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 10px; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 24); }"
        )
        self.cancel_button.clicked.connect(lambda: self.cancel_requested.emit(self.source))
        top_row.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        body.addLayout(top_row)

        self.detail_label = ElidedLabel()
        self.detail_label.setFont(ui_font(theme.FONT_DETAIL))
        self.detail_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        body.addWidget(self.detail_label)

        self.progress_bar = _MiniProgressBar(self, height=4)
        body.addSpacing(2)
        body.addWidget(self.progress_bar)

        root.addLayout(body, 1)
        self.update_operation(operation)

    def set_accent(self, accent: str) -> None:
        self.spinner.set_accent(accent)
        self.update()

    def update_operation(self, operation: _Operation) -> None:
        self._cancelable = bool(operation.cancelable)
        title, detail = _format_process_text(self.source, operation)
        self.title_label.setText(title)
        if operation.value is not None:
            self.percent_label.setText(f"{operation.value / 10:.0f}%")
            self.percent_label.setVisible(True)
        else:
            self.percent_label.setText("")
            self.percent_label.setVisible(False)
        self.detail_label.setText(detail)
        self.cancel_button.setVisible(self._cancelable)
        self.progress_bar.set_progress(operation.value)


class ProgressViewerPopup(QWidget):
    """Theme- and appearance-aware popup listing all active processes with in-out animation."""

    cancel_requested = pyqtSignal(str)
    closed = pyqtSignal()

    _CARD_WIDTH = 320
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

        self._rows: dict[str, _ProcessRow] = {}
        self._closing = False
        self._target_pos = QPoint(0, 0)
        self._open_progress = 1.0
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

        self._title_label = QLabel("Processes")
        self._title_label.setFont(ui_font(theme.FONT_BODY, bold=True))
        self._title_label.setStyleSheet(f"color: {TEXT}; background: transparent;")
        header_layout.addWidget(self._title_label)

        header_layout.addStretch(1)

        self._count_label = QLabel("Idle")
        self._count_label.setFont(ui_font(theme.FONT_DETAIL))
        self._count_label.setStyleSheet(f"color: {MUTED}; background: transparent;")
        header_layout.addWidget(self._count_label)
        outer.addWidget(header)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: rgba(255, 255, 255, {theme.GLASS_BORDER_ALPHA}); border: none;")
        outer.addWidget(divider)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setStyleSheet("background: transparent;")

        self._list_host = QWidget()
        self._list_host.setStyleSheet("background: transparent;")
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 4, 0, 6)
        self._list_layout.setSpacing(2)

        self._empty_label = QLabel("No active processes")
        self._empty_label.setFont(ui_font(theme.FONT_DETAIL))
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setStyleSheet(f"color: {MUTED}; padding: 18px 14px; background: transparent;")
        self._list_layout.addWidget(self._empty_label)

        self._scroll.setWidget(self._list_host)
        outer.addWidget(self._scroll)

    def _appearance(self) -> theme.GlassAppearance:
        source = find_artwork_background(self._anchor) if self._anchor is not None else None
        return source.appearance if source is not None else theme.DEFAULT_APPEARANCE

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        for row in self._rows.values():
            row.set_accent(accent)
        self.update()

    def sync_appearance(self) -> None:
        self.update()

    def _on_anim_step(self, value: object) -> None:
        progress = float(value)
        self._open_progress = progress
        offset = round((1.0 - progress) * -8.0)
        self.move(self._target_pos.x(), self._target_pos.y() + offset)
        self.setWindowOpacity(max(0.0, min(1.0, progress)))

    def _on_anim_finished(self) -> None:
        if self._closing:
            self._closing = False
            self._open_progress = 1.0
            self.hide()
            self.setWindowOpacity(1.0)
        else:
            self._open_progress = 1.0
            self.move(self._target_pos)
            self.setWindowOpacity(1.0)

    def set_operations(self, operations: list[tuple[str, _Operation]]) -> None:
        count = len(operations)
        self._count_label.setText(f"{count} Active" if count > 0 else "Idle")
        self._empty_label.setVisible(count == 0)

        incoming_sources = [source for source, _op in operations]
        for source in list(self._rows.keys()):
            if source not in incoming_sources:
                row = self._rows.pop(source)
                self._list_layout.removeWidget(row)
                row.deleteLater()

        for index, (source, operation) in enumerate(operations):
            row = self._rows.get(source)
            if row is None:
                row = _ProcessRow(source, operation, self._list_host)
                row.set_accent(self._accent)
                row.cancel_requested.connect(self.cancel_requested.emit)
                self._rows[source] = row
                self._list_layout.insertWidget(index, row)
            else:
                if self._list_layout.indexOf(row) != index:
                    self._list_layout.removeWidget(row)
                    self._list_layout.insertWidget(index, row)
                row.update_operation(operation)

        self._sync_height()

    def _sync_height(self) -> None:
        self._list_host.adjustSize()
        content_h = self._list_host.sizeHint().height()
        scroll_h = min(260, max(48, content_h))
        self._scroll.setFixedHeight(scroll_h)
        self.adjustSize()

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
            self._open_progress = 0.0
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
            if isinstance(self._anchor, ProgressViewerButton):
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
        if isinstance(self._anchor, ProgressViewerButton):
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


class ProgressViewerButton(QAbstractButton):
    """Compact titlebar progress viewer pill: idle icon when quiet, expands with progress when active."""

    cancel_requested = pyqtSignal(str)

    _IDLE_WIDTH = 36
    _ACTIVE_WIDTH = 136
    _HEIGHT = 34

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._operations: list[tuple[str, _Operation]] = []
        self._current_source: str | None = None
        self._active = False
        self._hovered = False
        self._accent = theme.DEFAULT_ACCENT
        self._popup: ProgressViewerPopup | None = None
        self._suppress_next_toggle = False

        self.setFixedHeight(self._HEIGHT)
        self.setFixedWidth(self._IDLE_WIDTH)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Processes")
        self.setAccessibleName("Processes")

        self._bar = _MiniProgressBar(self, height=4)
        self._bar.setVisible(False)

        self._width_anim = QVariantAnimation(self)
        self._width_anim.setDuration(180)
        self._width_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim.valueChanged.connect(self._on_width_step)

        self.clicked.connect(self.toggle_popup)
        self._layout_bar()

    def mark_popup_dismissed_by_anchor(self) -> None:
        self._suppress_next_toggle = True
        QTimer.singleShot(350, self._clear_suppress_toggle)

    def _clear_suppress_toggle(self) -> None:
        self._suppress_next_toggle = False

    def _on_width_step(self, value: object) -> None:
        self.setFixedWidth(int(round(float(value))))
        self._layout_bar()

    def _layout_bar(self) -> None:
        bar_x = 31
        bar_w = max(0, self.width() - bar_x - 11)
        bar_y = (self.height() - self._bar.height()) // 2
        self._bar.setGeometry(bar_x, bar_y, bar_w, self._bar.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_bar()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._accent = colors.get("btn_primary", theme.DEFAULT_ACCENT)
        if self._popup is not None:
            self._popup.set_accent(self._accent)
        self.update()

    def sync_appearance(self) -> None:
        if self._popup is not None:
            self._popup.sync_appearance()
        self.update()

    def _ensure_popup(self) -> ProgressViewerPopup:
        if self._popup is None:
            self._popup = ProgressViewerPopup(self)
            self._popup.set_accent(self._accent)
            self._popup.cancel_requested.connect(self.cancel_requested.emit)
            self._popup.closed.connect(self.update)
        return self._popup

    def toggle_popup(self) -> None:
        if self._suppress_next_toggle:
            self._suppress_next_toggle = False
            return
        popup = self._ensure_popup()
        if popup.isVisible() and not popup._closing:
            popup.close_animated(animate=not reduced_motion(self))
            self.update()
            return
        popup.set_operations(self._operations)
        popup.open_for(self)
        self.update()

    def set_operations(self, operations: list[tuple[str, _Operation]], current_source: str | None = None) -> None:
        self._operations = list(operations)
        self._current_source = current_source
        active = bool(self._operations)
        if active:
            top = self._operations[0][1]
            self._bar.set_progress(top.value)
            if top.value is not None:
                self.setToolTip(f"{top.label} ({top.value / 10:.0f}%)")
            else:
                self.setToolTip(top.label or "Working...")
        else:
            self.setToolTip("Processes")

        if self._popup is not None and self._popup.isVisible():
            self._popup.set_operations(self._operations)

        if self._active != active:
            self._active = active
            self._bar.setVisible(active)
            target_w = self._ACTIVE_WIDTH if active else self._IDLE_WIDTH
            if not self.isVisible() or reduced_motion(self):
                self._width_anim.stop()
                self.setFixedWidth(target_w)
                self._layout_bar()
            else:
                self._width_anim.stop()
                self._width_anim.setStartValue(self.width())
                self._width_anim.setEndValue(target_w)
                self._width_anim.start()
        self.update()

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
        painter.end()

        icon_color = TEXT if (self._active or popup_open or self._hovered) else MUTED
        pm = ui_pixmap("download", icon_color, 16)
        if not pm.isNull():
            painter = QPainter(self)
            icon_x = 10.0 if self._active or self.width() > self._IDLE_WIDTH + 8 else (self.width() - 16.0) * 0.5
            icon_y = (self.height() - 16.0) * 0.5
            painter.drawPixmap(QPoint(int(round(icon_x)), int(round(icon_y))), pm)
            painter.end()
