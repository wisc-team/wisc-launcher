"""Interactive Skins preview with background software and OpenGL rendering."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import math
from multiprocessing import get_context
import time
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from wisc.ui import skin_gl, theme
from wisc.ui.skin_animator import SkinAnimator
from wisc.ui.tasks import LatestServiceTask, ServiceRunner

if TYPE_CHECKING:
    from wisc.services.skins import SkinPose, SkinRenderer


_FRAME_INTERVAL = 0.016
_IDLE_INTERVAL_MS = 33
_DRAG_DAMPING = 8.0
_MAX_PITCH = 35.0


class SkinPreview(QWidget):
    rotated = pyqtSignal()
    render_failed = pyqtSignal(str)

    def __init__(self, runner: ServiceRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self._runner = runner
        self._renderer: SkinRenderer | None = None
        self._frame = QPixmap()
        self._task = LatestServiceTask(runner)
        self._frame_requested = False
        self._rendering = False
        self._next_frame_at = 0.0
        self._generation = 0
        self._closed = False
        self._drag = None
        self._last_drag_time = 0.0
        self._hover_pos: QPointF | None = None
        self._idle_animations = True
        self._cursor_tracking = False
        self._reduce_motion = False
        self._inspect_view = False
        self._animator = SkinAnimator()
        self._part_poses: SkinPose | None = None
        self._gl_pool: ProcessPoolExecutor | None = None
        self._gl_token: int | None = None
        self._gl_ready = False
        self._gl_disabled = False
        self._uploaded_renderer: SkinRenderer | None = None

        self.yaw, self.pitch = -25.0, 10.0
        self._target_yaw, self._target_pitch = -25.0, 10.0
        self._vel_yaw, self._vel_pitch = 0.0, 0.0
        self._gliding = False
        self._glide_from = (self.yaw, self.pitch)
        self._glide_started = self._glide_duration = 0.0
        self._last_tick = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._anim_timer.setInterval(_IDLE_INTERVAL_MS)
        self._anim_timer.timeout.connect(self._tick_animation)

        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame_timer.timeout.connect(self._render_frame)
        runner.closing.connect(self.shutdown)

        self.setMinimumSize(240, 260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Skin preview")
        self.setAccessibleDescription("Drag or use arrow keys to rotate. Double-click or press Home to reset.")

    def sizeHint(self) -> QSize:
        return QSize(300, 330)

    def set_animation_options(self, *, idle_animations: bool, cursor_tracking: bool,
                              reduce_motion: bool = False) -> None:
        self._idle_animations = idle_animations
        self._cursor_tracking = cursor_tracking
        changed = self._reduce_motion != reduce_motion
        self._reduce_motion = reduce_motion
        self.setMouseTracking(cursor_tracking and not reduce_motion)
        if not self.hasMouseTracking():
            self._hover_pos = None
        if changed and reduce_motion:
            if self._gliding:
                self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
            self._gliding = False
            self._vel_yaw = self._vel_pitch = 0.0
            self._animator.reset()
            self._part_poses = None
            self._anim_timer.stop()
            self._generation += 1
            self.request_frame()
        elif not reduce_motion:
            self._start_animation()

    def set_renderer(self, renderer: SkinRenderer | None) -> None:
        if self._closed or renderer is self._renderer:
            return
        self.suspend()
        self._renderer = renderer
        self._animator.reset()
        self._part_poses = None
        self._frame = QPixmap()
        self.update()
        self.request_frame()
        self._start_animation()

    def set_view(self, yaw: float, pitch: float, *, animate: bool = True, inspect: bool = False) -> None:
        self._inspect_view = inspect
        self._vel_yaw = self._vel_pitch = 0.0
        self._target_yaw = yaw % 360.0
        offset = self._target_yaw - self.yaw
        if offset < -180.0:
            self._target_yaw += 360.0
        elif offset >= 180.0:
            self._target_yaw -= 360.0
        self._target_pitch = max(-_MAX_PITCH, min(_MAX_PITCH, pitch))
        distance = max(abs(self._target_yaw - self.yaw), abs(self._target_pitch - self.pitch))
        self._gliding = animate and not self._reduce_motion and self.isVisible() and distance > 0.0
        if self._gliding:
            self._glide_from = (self.yaw, self.pitch)
            self._glide_started = time.perf_counter()
            self._glide_duration = 0.22 + 0.20 * distance / 180.0
        else:
            self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
            self.request_frame()
        self._start_animation()

    def _start_animation(self) -> None:
        if self._closed or self._reduce_motion or self._renderer is None or not self.isVisible():
            return
        moving = self._gliding or self._vel_yaw or self._vel_pitch or self._drag is not None
        interval = 16 if moving else _IDLE_INTERVAL_MS
        if self._anim_timer.interval() != interval:
            self._anim_timer.setInterval(interval)
        if not self._anim_timer.isActive():
            self._last_tick = time.perf_counter()
            self._anim_timer.start()

    def _pointer_gaze(self, renderer: SkinRenderer) -> tuple[float, float] | None:
        if self._hover_pos is None or self._drag is not None or not self._cursor_tracking:
            return None
        rect = self._preview_rect()
        scale = rect.height() / skin_gl.PREVIEW_HEIGHT
        if scale <= 0.0:
            return None
        pitch = math.radians(self.pitch)
        yaw = math.radians(self.yaw + renderer.rest_pose["head"][4])
        head_y = renderer.rest_pose["head"][1] + 4.0
        center_offset = skin_gl.PREVIEW_Y_OFFSET - head_y * math.cos(pitch) * skin_gl.PREVIEW_SCALE
        center_y = rect.center().y() + scale * center_offset
        dx = (self._hover_pos.x() - rect.center().x()) / (scale * 106.0)
        dy = (self._hover_pos.y() - center_y) / (scale * 116.0)
        # Project the head's turn axes onto the screen, including side and rear views.
        yaw_target = dx * math.cos(yaw) - dy * math.sin(yaw) * math.sin(pitch)
        pitch_target = dy * math.cos(pitch)
        return 24.0 * max(-1.0, min(1.0, yaw_target)), 17.0 * max(-1.0, min(1.0, pitch_target))

    def _tick_animation(self) -> None:
        renderer = self._renderer
        if renderer is None or self._reduce_motion or not self.isVisible():
            self._anim_timer.stop()
            return
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last_tick))
        self._last_tick = now

        moved = False
        if self._gliding:
            progress = min(1.0, (now - self._glide_started) / self._glide_duration)
            eased = progress * progress * (3.0 - 2.0 * progress)
            from_yaw, from_pitch = self._glide_from
            self._gliding = progress < 1.0
            if self._gliding:
                self.yaw = (from_yaw + (self._target_yaw - from_yaw) * eased) % 360.0
                self.pitch = from_pitch + (self._target_pitch - from_pitch) * eased
            else:
                self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
            moved = True
        elif self._drag is None and (self._vel_yaw or self._vel_pitch):
            decay = math.exp(-_DRAG_DAMPING * dt)
            travel = (1.0 - decay) / _DRAG_DAMPING
            self.yaw = (self.yaw + self._vel_yaw * travel) % 360.0
            new_pitch = self.pitch + self._vel_pitch * travel
            self.pitch = max(-_MAX_PITCH, min(_MAX_PITCH, new_pitch))
            self._vel_yaw *= decay
            self._vel_pitch *= decay
            if abs(self._vel_yaw) < 1.0:
                self._vel_yaw = 0.0
            if self.pitch != new_pitch or abs(self._vel_pitch) < 1.0:
                self._vel_pitch = 0.0
            moved = True

        idle = self._idle_animations and not self._inspect_view and bool(renderer.rig_faces)
        gaze = None if self._inspect_view else self._pointer_gaze(renderer)
        if idle or gaze is not None or self._part_poses is not None:
            spin = self._vel_yaw
            if self._drag is not None:
                spin *= math.exp(-16.0 * (now - self._last_drag_time))
            pose = self._animator.step(dt, renderer.rest_pose, idle=idle, spin_vel=spin,
                                       gaze=gaze, dragging=self._drag is not None)
            pose = None if pose == renderer.rest_pose else pose
            if pose != self._part_poses:
                self._part_poses = pose
                moved = True
        if moved:
            self.request_frame()
        if idle or moved:
            self._start_animation()
        else:
            self._anim_timer.stop()

    def request_frame(self) -> None:
        if self._closed or not self.isVisible() or self._renderer is None:
            return
        self._frame_requested = True
        self._schedule_frame()

    def _schedule_frame(self) -> None:
        # While a frame is running, keep only the latest pose in yaw and pitch.
        if self._frame_requested and not self._rendering and not self._frame_timer.isActive():
            delay = max(0, math.ceil((self._next_frame_at - time.perf_counter()) * 1000))
            self._frame_timer.start(delay)

    def _render_frame(self) -> None:
        renderer = self._renderer
        if renderer is None or not self.isVisible():
            return
        self._frame_requested = False
        self._rendering = True
        self._next_frame_at = time.perf_counter() + _FRAME_INTERVAL
        generation = self._generation
        yaw, pitch = self.yaw, self.pitch
        part_poses = self._part_poses
        pool = self._gl_pool
        if self._gl_ready and pool is not None and renderer.rig_faces:
            faces = None if renderer is self._uploaded_renderer else renderer.rig_faces
            gl_pose = renderer.rest_pose if part_poses is None else part_poses

            def render_gl() -> QImage:
                pixels = pool.submit(skin_gl.render_frame, yaw, pitch, faces, gl_pose).result()
                if pixels is None:
                    return QImage()
                return QImage(pixels, skin_gl.FRAME_WIDTH, skin_gl.FRAME_HEIGHT, skin_gl.FRAME_FORMAT).copy()

            def gl_failed(_error: Exception | None = None) -> None:
                self._stop_gl()
                self._finish_frame(generation)
                self.request_frame()

            def gl_ready(image: QImage) -> None:
                if image.isNull():
                    gl_failed()
                    return
                self._uploaded_renderer = renderer
                self._finish_frame(generation, image)

            self._task.submit(render_gl, gl_ready, gl_failed)
            return

        def render_software() -> QImage:
            image = renderer.render(yaw, pitch, width=skin_gl.PREVIEW_WIDTH, height=skin_gl.PREVIEW_HEIGHT,
                                    scale=skin_gl.PREVIEW_SCALE, part_poses=part_poses)
            return QImage(
                image.tobytes(),
                image.width,
                image.height,
                image.width * 4,
                QImage.Format.Format_RGBA8888,
            ).copy()

        self._task.submit(
            render_software,
            lambda image: self._finish_frame(generation, image),
            lambda error: self._finish_frame(generation, error=error),
        )
        if renderer.faces and pool is None and not self._gl_disabled:
            self._start_gl()

    def _finish_frame(self, generation: int, image: QImage | None = None,
                      *, error: Exception | None = None) -> None:
        self._rendering = False
        if generation == self._generation and self.isVisible():
            if error is not None:
                self.render_failed.emit(f"Could not render the skin: {error}")
            elif image is not None:
                self._frame = QPixmap.fromImage(image)
                self.update()
        self._schedule_frame()

    def _start_gl(self) -> None:
        def ready(initialized: bool) -> None:
            self._gl_token = None
            if initialized:
                self._gl_ready = True
                if self._renderer is not None and self._renderer.rig_faces:
                    self.request_frame()
            else:
                self._stop_gl()

        try:
            # PyQt's native OpenGL calls can hold the GIL through startup and readback.
            self._gl_pool = pool = ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"))
            self._gl_token = self._runner.submit(
                lambda: pool.submit(skin_gl.initialize).result(), ready, lambda _error: ready(False),
            )
        except (OSError, RuntimeError):
            self._stop_gl()

    def _stop_gl(self) -> None:
        self._runner.cancel(self._gl_token)
        self._gl_token = None
        self._gl_ready = False
        self._gl_disabled = True
        self._uploaded_renderer = None
        if self._gl_pool is not None:
            self._gl_pool.shutdown(wait=False, cancel_futures=True)
            self._gl_pool = None

    def suspend(self) -> None:
        self._generation += 1
        self._frame_requested = False
        self._anim_timer.stop()
        self._frame_timer.stop()
        if self._gliding:
            self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
        self._gliding = False
        self._end_drag()
        self._hover_pos = None

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.suspend()
        self._task.close()
        self._stop_gl()
        self._renderer = None
        self._frame = QPixmap()

    def hideEvent(self, event) -> None:
        self.suspend()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.request_frame()
        self._start_animation()

    def enterEvent(self, event) -> None:
        if self.hasMouseTracking():
            self._hover_pos = event.position()
            self._start_animation()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_pos is not None:
            self._hover_pos = None
            self._start_animation()
        super().leaveEvent(event)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate) and getattr(self, "_drag", None) is not None:
            self._end_drag()
            self._hover_pos = None
            self._start_animation()
        return super().event(event)

    def _end_drag(self, *, coast: bool = False) -> None:
        self._drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if (not coast or self._reduce_motion or time.perf_counter() - self._last_drag_time > 0.08
                or max(abs(self._vel_yaw), abs(self._vel_pitch)) < 8.0):
            self._vel_yaw = self._vel_pitch = 0.0

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.position()
            self._last_drag_time = time.perf_counter()
            self._gliding = False
            self._vel_yaw = 0.0
            self._vel_pitch = 0.0
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._start_animation()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            now = time.perf_counter()
            dt = max(0.004, now - self._last_drag_time)
            self._last_drag_time = now
            delta = event.position() - self._drag
            self._drag = event.position()
            if delta.isNull():
                event.accept()
                return
            self._inspect_view = False
            dyaw = delta.x() * 0.70
            dpitch = delta.y() * 0.45
            self.yaw = (self.yaw + dyaw) % 360.0
            previous_pitch = self.pitch
            self.pitch = max(-_MAX_PITCH, min(_MAX_PITCH, self.pitch + dpitch))
            if not self._reduce_motion:
                blend = 1.0 - math.exp(-dt / 0.035)
                speed_yaw = max(-260.0, min(260.0, dyaw / dt))
                speed_pitch = max(-120.0, min(120.0, (self.pitch - previous_pitch) / dt))
                self._vel_yaw += (speed_yaw - self._vel_yaw) * blend
                self._vel_pitch += (speed_pitch - self._vel_pitch) * blend
                self._start_animation()
            self.rotated.emit()
            self.request_frame()
            event.accept()
        else:
            if self.hasMouseTracking():
                self._hover_pos = event.position()
                self._start_animation()
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._end_drag(coast=True)
            position = event.position()
            self._hover_pos = position if self.hasMouseTracking() and QRectF(self.rect()).contains(position) else None
            self._start_animation()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_drag()
            self.set_view(-25.0, 10.0)
            self.rotated.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        delta = {
            Qt.Key.Key_Left: (-15.0, 0.0),
            Qt.Key.Key_Right: (15.0, 0.0),
            Qt.Key.Key_Up: (0.0, -8.0),
            Qt.Key.Key_Down: (0.0, 8.0),
        }.get(event.key())
        if delta is not None:
            base_yaw = self._target_yaw if self._gliding else self.yaw
            base_pitch = self._target_pitch if self._gliding else self.pitch
            self.set_view(base_yaw + delta[0], base_pitch + delta[1])
        elif event.key() == Qt.Key.Key_Home:
            self.set_view(-25.0, 10.0)
        else:
            super().keyPressEvent(event)
            return
        self.rotated.emit()
        event.accept()

    def _preview_rect(self) -> QRectF:
        scale = min(self.width() / skin_gl.PREVIEW_WIDTH, self.height() / skin_gl.PREVIEW_HEIGHT, 1.5)
        width, height = skin_gl.PREVIEW_WIDTH * scale, skin_gl.PREVIEW_HEIGHT * scale
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)

    def paintEvent(self, event) -> None:
        if self._frame.isNull() and not (self.hasFocus() and self.property("keyboardFocus")):
            return
        painter = QPainter(self)
        if not self._frame.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(self._preview_rect(), self._frame, QRectF(self._frame.rect()))
        if self.hasFocus() and self.property("keyboardFocus"):
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), theme.STROKE_FOCUS))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            focus_radius = float(theme.scaled_radius(theme.RADIUS_BUTTON))
            painter.drawRoundedRect(
                QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                focus_radius,
                focus_radius,
            )
