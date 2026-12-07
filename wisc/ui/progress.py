"""Window-owned progress shared by Qt pages; updates run on the GUI thread."""

from dataclasses import dataclass

from PyQt6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QPoint, QRectF, QSignalBlocker, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QProgressBar, QVBoxLayout, QWidget

from wisc.ui import theme as theme
from wisc.ui.components import find_artwork_background, reduced_motion
from wisc.ui.theme import TEXT, ui_font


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

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._operations: dict[str, _Operation] = {}
        self._current_source: str | None = None
        self._active = False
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

    def _render(self) -> None:
        if not self._operations:
            self._current_source = None
            # Keep the progress strip intact until it has slid out of view.
            self._set_active(False)
            return
        # Later starts win equal priorities; updates keep their original ordering.
        self._current_source = max(reversed(self._operations), key=lambda key: self._operations[key].priority)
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
