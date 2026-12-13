"""Shared animated settings slider with optional steps and explicit commits."""

from PyQt6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPalette, QRadialGradient
from PyQt6.QtWidgets import QSlider, QWidget

from wisc.ui import theme
from wisc.ui.components import reduced_motion


class ModernSlider(QSlider):
    valueCommitted = pyqtSignal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        minimum: int = 0,
        maximum: int = 100,
        snap_step: int | None = None,
    ):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setObjectName("modernSlider")
        self._position_motion = self._make_animation(float(self.value()))
        self._thumb_motion = self._make_animation(0.0)
        self._drag_offset = 0.0
        self._drag_start_value: int | None = None
        self.set_snapping(snap_step)
        self.setRange(minimum, maximum)
        self.setFixedHeight(theme.SEGMENT_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _make_animation(self, initial: float) -> QVariantAnimation:
        animation = QVariantAnimation(self)
        animation.setStartValue(initial)
        animation.setEndValue(initial)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(lambda _value: self.update())
        return animation

    def _animate_to(self, animation: QVariantAnimation, target: float, duration: int) -> None:
        animate = duration > 0 and self.isVisible() and self.isEnabled() and not reduced_motion(self)
        if animate and animation.endValue() == target:
            return
        start = animation.currentValue() if animate else target
        animation.stop()
        animation.setStartValue(start)
        animation.setEndValue(target)
        if animate:
            animation.setDuration(duration)
            animation.start()

    def set_snapping(self, step: int | None) -> None:
        """None allows every integer value; a positive step enables snapping."""
        if step is not None and step < 1:
            raise ValueError("Slider snap step must be positive")
        self.snap_step = step
        self.setSingleStep(step or 1)
        self.setPageStep((step or 1) * 4)
        self.update()

    def setValue(self, value: int) -> None:
        value = max(self.minimum(), min(self.maximum(), value))
        if self.snap_step and value not in (self.minimum(), self.maximum()):
            value = self.minimum() + round((value - self.minimum()) / self.snap_step) * self.snap_step
        super().setValue(max(self.minimum(), min(self.maximum(), value)))

    def sliderChange(self, change: QSlider.SliderChange) -> None:
        super().sliderChange(change)
        if change == QSlider.SliderChange.SliderValueChange:
            duration = theme.SLIDER_VALUE_MS
            if self.isSliderDown():
                duration = theme.SLIDER_SNAP_MS if self.snap_step else 0
            self._animate_to(self._position_motion, float(self.value()), duration)
        elif change == QSlider.SliderChange.SliderRangeChange:
            value = max(self.minimum(), min(self.maximum(), self.value()))
            self._animate_to(self._position_motion, float(value), 0)

    def _travel(self) -> tuple[float, float]:
        inset = min(theme.SLIDER_INSET, self.width() / 3)
        return inset, self.width() - 2 * inset

    def _reversed(self) -> bool:
        return self.invertedAppearance() != (self.layoutDirection() == Qt.LayoutDirection.RightToLeft)

    def _value_x(self, value: float) -> float:
        left, span = self._travel()
        ratio = (value - self.minimum()) / max(1, self.maximum() - self.minimum())
        return left + span * (1 - ratio if self._reversed() else ratio)

    def _move_to(self, x: float) -> None:
        left, span = self._travel()
        if span <= 0:
            return
        ratio = max(0.0, min(1.0, (x - self._drag_offset - left) / span))
        if self._reversed():
            ratio = 1.0 - ratio
        self.setValue(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def _thumb_emphasis(self, hovered: bool) -> float:
        if self.isSliderDown():
            return 1.0
        return 0.55 if hovered else 0.0

    def _update_thumb(self, hovered: bool) -> None:
        self._animate_to(self._thumb_motion, self._thumb_emphasis(hovered), theme.SLIDER_FEEDBACK_MS)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._update_thumb(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._update_thumb(False)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._drag_start_value = self.value()
            x = event.position().x()
            displayed = self.value() if reduced_motion(self) else self._position_motion.currentValue()
            on_thumb = abs(x - self._value_x(displayed)) <= theme.SLIDER_THUMB_SIZE[0] / 2
            self._drag_offset = x - self._value_x(self.value()) if on_thumb else 0.0
            self.setSliderDown(True)
            self._move_to(x)
            self._update_thumb(True)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self._move_to(event.position().x())
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self._move_to(event.position().x())
            self._drag_start_value = None
            self.setSliderDown(False)
            self._update_thumb(self.rect().contains(event.position().toPoint()))
            self.valueCommitted.emit(self.value())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:
        if self._drag_start_value is not None:
            self.setSliderDown(False)
            self.setValue(self._drag_start_value)
            self._drag_start_value = None
        self._animate_to(self._position_motion, float(self.value()), 0)
        self._animate_to(self._thumb_motion, 0.0, 0)
        super().hideEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        directions = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1,
                      Qt.Key.Key_Down: -1, Qt.Key.Key_Up: 1}
        if key in directions:
            direction = directions[key]
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                direction *= -1
            self.setValue(self.value() + direction * self.singleStep())
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self.setValue(self.value() + self.pageStep() * (1 if key == Qt.Key.Key_PageUp else -1))
        elif key == Qt.Key.Key_Home:
            self.setValue(self.minimum())
        elif key == Qt.Key.Key_End:
            self.setValue(self.maximum())
        else:
            return super().keyPressEvent(event)
        self.valueCommitted.emit(self.value())
        event.accept()

    def wheelEvent(self, event) -> None:
        # A scrolling settings page must not change a value by accident.
        event.ignore()

    def _paint_track(self, painter: QPainter, y: float, x: float, value: float, accent: QColor) -> None:
        left, span = self._travel()
        half_height = theme.SLIDER_TRACK_HEIGHT / 2
        track = QRectF(left - half_height, y - half_height, span + 2 * half_height, 2 * half_height)
        radius = min(half_height, theme.scaled_radius(half_height))
        shape = QPainterPath()
        shape.addRoundedRect(track, radius, radius)
        text = theme.TEXT if self.isEnabled() else theme.DISABLED_TEXT
        top_alpha, bottom_alpha = theme.SLIDER_TRACK_ALPHA
        surface = QLinearGradient(track.topLeft(), track.bottomLeft())
        surface.setColorAt(0, theme.with_alpha(text, top_alpha))
        surface.setColorAt(1, theme.with_alpha(text, bottom_alpha))
        painter.fillPath(shape, surface)

        if value > self.minimum():
            live = QLinearGradient(track.topLeft(), track.bottomLeft())
            live.setColorAt(0, accent.lighter(112))
            live.setColorAt(1, accent.darker(111))
            if value < self.maximum():
                if self._reversed():
                    track.setLeft(x)
                else:
                    track.setRight(x)
            painter.save()
            painter.setClipRect(track)
            painter.fillPath(shape, live)
            painter.restore()

        value_span = self.maximum() - self.minimum()
        if self.snap_step and self.snap_step * span >= value_span * theme.SLIDER_MIN_TICK_SPACING:
            active_text = self.palette().color(QPalette.ColorRole.HighlightedText)
            active_tick = theme.with_alpha(active_text, theme.SLIDER_TICK_ALPHA)
            inactive_tick = theme.with_alpha(text, theme.SLIDER_TICK_ALPHA)
            for tick in range(self.minimum() + self.snap_step, self.maximum(), self.snap_step):
                painter.setBrush(active_tick if tick <= value else inactive_tick)
                tick_x = self._value_x(tick)
                painter.drawEllipse(QPointF(tick_x, y), theme.SLIDER_TICK_RADIUS, theme.SLIDER_TICK_RADIUS)

    def _paint_thumb(self, painter: QPainter, x: float, y: float, accent: QColor, emphasis: float) -> None:
        focus = self.hasFocus() and bool(self.property("keyboardFocus"))
        halo_strength = max(emphasis, 0.85 if focus else 0.0)
        if self.isEnabled() and halo_strength > 0:
            halo_radius = theme.SLIDER_HALO_RADIUS
            center = QPointF(x, y)
            halo = QRadialGradient(center, halo_radius)
            halo.setColorAt(0.52, theme.with_alpha(accent, round(theme.SLIDER_HALO_ALPHA * halo_strength)))
            halo.setColorAt(1, theme.with_alpha(accent, 0))
            painter.setBrush(halo)
            painter.drawEllipse(center, halo_radius, halo_radius)

        width, height = theme.SLIDER_THUMB_SIZE
        width += theme.SLIDER_THUMB_GROWTH * emphasis
        height += theme.SLIDER_THUMB_GROWTH * emphasis
        thumb = QRectF(x - width / 2, y - height / 2, width, height)
        radius = min(width / 2, theme.scaled_radius(theme.SLIDER_THUMB_RADIUS))
        painter.setBrush(theme.with_alpha(theme.SURFACE, theme.SLIDER_SHADOW_ALPHA))
        painter.drawRoundedRect(thumb.translated(0, 1), radius, radius)
        thumb_color = QColor(theme.TEXT if self.isEnabled() else theme.DISABLED_TEXT)
        face = QLinearGradient(thumb.topLeft(), thumb.bottomLeft())
        face.setColorAt(0, thumb_color)
        face.setColorAt(1, thumb_color.darker(117))
        painter.setBrush(face)
        painter.drawRoundedRect(thumb, radius, radius)

        painter.setBrush(theme.with_alpha(theme.SURFACE, theme.SLIDER_GRIP_ALPHA))
        grip_width, grip_height = theme.SLIDER_GRIP_SIZE
        for grip_x in (x - grip_width * 1.5, x + grip_width * 0.5):
            grip = QRectF(grip_x, y - grip_height / 2, grip_width, grip_height)
            painter.drawRoundedRect(grip, grip_width / 2, grip_width / 2)

    def paintEvent(self, event) -> None:
        still = reduced_motion(self)
        value = self.value() if still else self._position_motion.currentValue()
        emphasis = self._thumb_emphasis(self.underMouse()) if still else self._thumb_motion.currentValue()
        x, y = self._value_x(value), self.height() / 2
        accent = (theme.accent_color()
                  if self.isEnabled() else QColor(theme.DISABLED_TEXT))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            self._paint_track(painter, y, x, value, accent)
            self._paint_thumb(painter, x, y, accent, emphasis)
