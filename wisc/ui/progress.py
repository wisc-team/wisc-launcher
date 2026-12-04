"""Window-owned progress shared by Qt pages; updates run on the GUI thread."""

from dataclasses import dataclass

from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QProgressBar, QVBoxLayout, QWidget

from wisc.ui import theme as theme
from wisc.ui.components import find_artwork_background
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
    """Progress bar that paints centered text with contrasting colors on filled vs unfilled halves."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._label_text = ""
        self._chunk_text_color = QColor("#171C14")
        self.setTextVisible(False)

    def set_label_text(self, text: str) -> None:
        if self._label_text != text:
            self._label_text = text
            self.update()

    def label_text(self) -> str:
        return self._label_text

    def set_chunk_text_color(self, color: str | QColor) -> None:
        parsed = QColor(color)
        if self._chunk_text_color != parsed:
            self._chunk_text_color = parsed
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._label_text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setFont(self.font())
        elided = painter.fontMetrics().elidedText(
            self._label_text,
            Qt.TextElideMode.ElideMiddle,
            max(0, self.width() - 16),
        )
        rect = QRectF(self.rect())
        span = self.maximum() - self.minimum()
        if span > 0:
            ratio = max(0.0, min(1.0, (self.value() - self.minimum()) / float(span)))
            chunk_w = rect.width() * ratio
            if chunk_w > 0.5:
                painter.save()
                painter.setClipRect(QRectF(0.0, 0.0, chunk_w, rect.height()))
                painter.setPen(self._chunk_text_color)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
                painter.restore()
            if chunk_w < rect.width() - 0.5:
                painter.save()
                painter.setClipRect(QRectF(chunk_w, 0.0, rect.width() - chunk_w, rect.height()))
                painter.setPen(QColor(TEXT))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
                painter.restore()
        else:
            painter.setPen(QColor(TEXT))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)


class ProgressHost(QWidget):
    """Auto-hiding bottom progress overlay that never shifts page layout."""

    cancel_requested = pyqtSignal(str)
    active_changed = pyqtSignal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._operations: dict[str, _Operation] = {}
        self._current_source: str | None = None
        self._active = False
        self._thin = True
        self._reveal = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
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
        layout.addWidget(self.bar)
        if parent is not None:
            parent.installEventFilter(self)
            self.hide()
        self._render()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self.bar.set_chunk_text_color(colors["btn_primary_text"])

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

    def _on_reveal_step(self, value: object) -> None:
        self._reveal = float(value)
        self._position_overlay()

    def _on_reveal_finished(self) -> None:
        if not self._active:
            self._reveal = 0.0
            if self.parentWidget() is not None:
                self.hide()

    def _set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self.active_changed.emit(active)
        if self.parentWidget() is None:
            return
        self._anim.stop()
        if active:
            self._position_overlay()
            self.show()
            self.raise_()
            self._anim.setDuration(200)
            self._anim.setStartValue(self._reveal)
            self._anim.setEndValue(1.0)
            self._anim.start()
        else:
            self._anim.setDuration(160)
            self._anim.setStartValue(self._reveal)
            self._anim.setEndValue(0.0)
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
            self.bar.set_label_text("")
            self._set_thin(True)
            self.bar.setRange(0, 1000)
            self.bar.setValue(0)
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
