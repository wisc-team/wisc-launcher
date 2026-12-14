"""Interactive Skins preview with background software and shared OpenGL rendering."""

from __future__ import annotations

import math
from threading import Event
import time
from typing import TYPE_CHECKING

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QImage, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QScrollArea, QSizePolicy, QWidget

from wisc.services.skins import CAPE_JOINTS, PREVIEW_HEIGHT, PREVIEW_SCALE, PREVIEW_WIDTH, PREVIEW_Y_OFFSET
from wisc.ui import performance, theme
from wisc.ui.skin_animator import SkinAnimator
from wisc.ui.tasks import LatestServiceTask, ServiceRunner

if TYPE_CHECKING:
    from wisc.services.skins import SkinPose, SkinRenderer
    from wisc.ui.gl_service import GLRenderService


_FRAME_INTERVAL = 1 / 60
_IDLE_INTERVAL_MS = 67
_THUMBNAIL_SIZE = (150, 200)
_DRAG_DAMPING = 8.0
_MAX_PITCH = 35.0
_PreviewView = tuple[tuple[str, str, bytes], float, float]


@performance.timed("skins.software_frame")
def _render_software(renderer: SkinRenderer, yaw: float, pitch: float, part_poses: SkinPose | None) -> QImage:
    image = renderer.render(yaw, pitch, width=PREVIEW_WIDTH, height=PREVIEW_HEIGHT,
                            scale=PREVIEW_SCALE, part_poses=part_poses)
    return QImage(
        image.tobytes(),
        image.width,
        image.height,
        image.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()


class SkinPreview(QWidget):
    rotated = pyqtSignal()
    render_failed = pyqtSignal(str)

    def __init__(self, runner: ServiceRunner, parent: QWidget | None = None,
                 *, scroll_area: QScrollArea | None = None, gl_service: GLRenderService | None = None):
        super().__init__(parent)
        self._runner = runner
        self._viewport = scroll_area.viewport() if scroll_area is not None else None
        self._host: QWidget | None = None
        self._active = False
        self._renderer: SkinRenderer | None = None
        self._frame = QPixmap()
        self._frame_view: _PreviewView | None = None
        self._render_view: _PreviewView | None = None
        # Visible frames should keep rendering while network jobs occupy the background workers.
        self._task = LatestServiceTask(runner, foreground=True)
        self._inactive = Event()
        self._frame_requested = False
        self._rendering = False
        self._next_frame_at = 0.0
        self._generation = 0
        self._closed = False
        self._drag = None
        self._last_drag_time = 0.0
        self._hover_pos: QPointF | None = None
        self._last_global_cursor: QPoint | None = None
        self._app_filter_installed = False
        self._idle_animations = True
        self._cursor_tracking = True
        self._reduce_motion = False
        self._inspect_view = False
        self._animator = SkinAnimator()
        self._part_poses: SkinPose | None = None
        self._gl_service = gl_service
        self._gl_client_id: int | None = None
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
        if scroll_area is not None:
            scroll_area.horizontalScrollBar().valueChanged.connect(self._sync_visibility)
            scroll_area.verticalScrollBar().valueChanged.connect(self._sync_visibility)
            self._viewport.installEventFilter(self)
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
            self.request_frame()
        elif not reduce_motion:
            self._start_animation()

    def set_renderer(self, renderer: SkinRenderer | None) -> None:
        if self._closed or renderer is self._renderer:
            return
        if renderer is not None and self._renderer is not None and renderer.preview_key == self._renderer.preview_key:
            return
        self.suspend()
        self._renderer = renderer
        self._animator.reset()
        self._part_poses = None
        self._restore_thumbnail()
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
        self._gliding = animate and not self._reduce_motion and self._active and distance > 0.0
        if self._gliding:
            self._glide_from = (self.yaw, self.pitch)
            self._glide_started = time.perf_counter()
            self._glide_duration = 0.22 + 0.20 * distance / 180.0
        else:
            self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
            self.request_frame()
        self._start_animation()

    def _start_animation(self) -> None:
        if self._closed or self._reduce_motion or self._renderer is None or not self._active:
            return
        moving = self._gliding or self._vel_yaw or self._vel_pitch or self._drag is not None
        if moving:
            interval = 17
        elif ((self._hover_pos is not None and not self._inspect_view)
              or (self._part_poses is not None and CAPE_JOINTS[-1] in self._part_poses)):
            interval = 34
        else:
            interval = _IDLE_INTERVAL_MS
        if self._anim_timer.interval() != interval:
            self._anim_timer.setInterval(interval)
        if not self._anim_timer.isActive():
            self._last_tick = time.perf_counter()
            self._anim_timer.start()

    def _pointer_gaze(self, renderer: SkinRenderer) -> tuple[float, float] | None:
        if self._hover_pos is None or self._drag is not None or not self._cursor_tracking:
            return None
        rect = self._preview_rect()
        scale = rect.height() / PREVIEW_HEIGHT
        if scale <= 0.0:
            return None
        pitch = math.radians(self.pitch)
        yaw = math.radians(self.yaw + renderer.rest_pose["head"][4])
        head_y = renderer.rest_pose["head"][1] + 4.0
        center_offset = PREVIEW_Y_OFFSET - head_y * math.cos(pitch) * PREVIEW_SCALE
        center_y = rect.center().y() + scale * center_offset
        dx = (self._hover_pos.x() - rect.center().x()) / (scale * 106.0)
        dy = (self._hover_pos.y() - center_y) / (scale * 116.0)
        # Project the head's turn axes onto the screen, including side and rear views.
        yaw_target = dx * math.cos(yaw) - dy * math.sin(yaw) * math.sin(pitch)
        pitch_target = dy * math.cos(pitch)
        return 24.0 * max(-1.0, min(1.0, yaw_target)), 17.0 * max(-1.0, min(1.0, pitch_target))

    def _tick_animation(self) -> None:
        renderer = self._renderer
        if renderer is None or self._reduce_motion or not self._active:
            self._anim_timer.stop()
            return
        now = time.perf_counter()
        dt = min(0.1, max(0.001, now - self._last_tick))
        self._last_tick = now

        moved = False
        has_cape = "cape" in renderer.rest_pose
        spin, tilt = self._vel_yaw, self._vel_pitch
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
            if has_cape and not self._inspect_view:
                rate = 6.0 * progress * (1.0 - progress) / self._glide_duration
                spin = (self._target_yaw - from_yaw) * rate
                tilt = (self._target_pitch - from_pitch) * rate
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
            spin, tilt = self._vel_yaw, self._vel_pitch
            moved = True

        idle = self._idle_animations and not self._inspect_view and bool(renderer.rig_faces)
        gaze = None if self._inspect_view else self._pointer_gaze(renderer)
        if self._cursor_tracking and not self._inspect_view and self._drag is None:
            host = self.window()
            if host is not None and host.isActiveWindow():
                global_pos = QCursor.pos()
                if self._last_global_cursor is None:
                    self._last_global_cursor = global_pos
                elif global_pos != self._last_global_cursor:
                    self._last_global_cursor = global_pos
                    self._hover_pos = QPointF(self.mapFromGlobal(global_pos))
                    gaze = self._pointer_gaze(renderer)
        dragging = self._drag is not None
        if dragging:
            drag_decay = math.exp(-16.0 * (now - self._last_drag_time))
            spin, tilt = spin * drag_decay, tilt * drag_decay
        if idle or gaze is not None or self._part_poses is not None or (has_cape and (spin or tilt)):
            pose = self._animator.step(dt, renderer.rest_pose, idle=idle, spin_vel=spin, tilt_vel=tilt,
                                       gaze=gaze, dragging=dragging)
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
        if self._closed or not self._active or self._renderer is None:
            return
        self._frame_requested = True
        self._schedule_frame()

    def _schedule_frame(self) -> None:
        # While a frame is running, keep only the latest pose in yaw and pitch.
        if self._frame_requested and not self._rendering and not self._frame_timer.isActive():
            delay = max(0, math.ceil((self._next_frame_at - time.perf_counter()) * 1000))
            self._frame_timer.start(delay)

    def _target_gl_size(self) -> tuple[int, int]:
        pixels = self._preview_rect().width() * self.devicePixelRatioF()
        # Reuse a few aspect-preserving sizes as the window or display changes.
        width = max(PREVIEW_WIDTH, min(450, math.ceil(pixels / 60) * 60))
        return width, width * PREVIEW_HEIGHT // PREVIEW_WIDTH

    def _render_frame(self) -> None:
        renderer = self._renderer
        if renderer is None or not self._active:
            return
        self._frame_requested = False
        self._rendering = True
        self._next_frame_at = time.perf_counter() + _FRAME_INTERVAL
        generation = self._generation
        yaw, pitch = self.yaw, self.pitch
        part_poses = self._part_poses
        self._render_view = (renderer.preview_key, yaw, pitch)

        if self._request_gl_frame(renderer, generation, yaw, pitch, part_poses):
            return

        inactive = self._inactive

        def render_software() -> QImage | None:
            if inactive.is_set():
                return None
            return _render_software(renderer, yaw, pitch, part_poses)

        self._task.submit(
            render_software,
            lambda image: self._finish_frame(generation, image),
            lambda error: self._finish_frame(generation, error=error),
        )

    def _request_gl_frame(self, renderer: SkinRenderer, generation: int, yaw: float, pitch: float,
                          part_poses: SkinPose | None) -> bool:
        service = self._gl_service
        if service is None or self._gl_disabled or not service.is_available or not renderer.rig_faces:
            return False
        from wisc.ui.skin_gl import SkinGLScene, SkinRenderPayload

        if self._gl_client_id is None:
            self._gl_client_id = service.register_client(SkinGLScene(), self._on_gl_frame, self._on_gl_error, owner=self)
        faces = None if renderer is self._uploaded_renderer else renderer.rig_faces
        width, height = self._target_gl_size()
        payload = SkinRenderPayload(yaw, pitch, faces, part_poses or renderer.rest_pose, width, height)
        if self._gl_client_id is not None and service.request_render(self._gl_client_id, generation, payload):
            return True
        self._gl_disabled = True
        self._release_gl()
        return False

    def _on_gl_frame(self, generation: int, image: QImage | None) -> None:
        if self._closed or generation != self._generation:
            return
        if image is None or image.isNull():
            self._on_gl_error(generation, "Empty OpenGL frame.")
            return
        self._gl_ready = True
        self._uploaded_renderer = self._renderer
        self._finish_frame(generation, image)

    def _on_gl_error(self, generation: int, _message: str) -> None:
        if self._closed or generation != self._generation:
            return
        self._gl_disabled = True
        self._release_gl()
        self._finish_frame(generation)
        self.request_frame()

    @performance.timed("skins.publish_frame")
    def _finish_frame(self, generation: int, image: QImage | None = None,
                      *, error: Exception | None = None) -> None:
        if self._closed or generation != self._generation:
            return
        self._rendering = False
        if self._active:
            if error is not None:
                self.render_failed.emit(f"Could not render the skin: {error}")
            elif image is not None:
                self._frame = QPixmap.fromImage(image)
                self._frame_view = self._render_view
                self.update()
        self._render_view = None
        self._schedule_frame()

    def _release_gl(self) -> None:
        self._gl_ready = False
        self._uploaded_renderer = None
        if self._gl_client_id is not None:
            self._gl_service.unregister_client(self._gl_client_id)
            self._gl_client_id = None

    def _restore_thumbnail(self) -> None:
        cached = getattr(self._runner, "_skin_thumbnail", None)
        if self._active and self._renderer is not None and cached is not None:
            view, thumbnail = cached
            if view == (self._renderer.preview_key, self.yaw, self.pitch):
                self._frame = thumbnail
                self.update()

    def suspend(self) -> None:
        if not self._closed and self._frame_view is not None:
            # The launcher retains one small recent view across every preview.
            thumbnail = self._frame.scaled(*_THUMBNAIL_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.SmoothTransformation)
            self._runner._skin_thumbnail = (self._frame_view, thumbnail)
        self._frame = QPixmap()
        self._frame_view = self._render_view = None
        self._generation += 1
        self._inactive.set()
        self._inactive = Event()
        self._task.invalidate()
        self._frame_requested = False
        self._rendering = False
        self._next_frame_at = 0.0
        self._release_gl()
        self._anim_timer.stop()
        self._frame_timer.stop()
        if self._gliding:
            self.yaw, self.pitch = self._target_yaw % 360.0, self._target_pitch
        self._gliding = False
        self._end_drag()
        self._hover_pos = None
        self._last_global_cursor = None
        self._remove_app_filter()

    def _install_app_filter(self) -> None:
        if not self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._app_filter_installed = True

    def _remove_app_filter(self) -> None:
        if self._app_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._app_filter_installed = False

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.suspend()
        self._task.close()
        self._renderer = None

    def hideEvent(self, event) -> None:
        if self._active:
            self._active = False
            self.suspend()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        host = self.window()
        if host is not self._host:
            if self._host is not None:
                self._host.removeEventFilter(self)
            self._host = host
            host.installEventFilter(self)
        self._install_app_filter()
        self._sync_visibility()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_visibility()
        if self._gl_service is not None:
            self.request_frame()

    def eventFilter(self, watched, event) -> bool:
        event_type = event.type()
        if ((watched is self._host and event_type == QEvent.Type.WindowStateChange)
                or (watched is self._viewport and event_type == QEvent.Type.Resize)):
            self._sync_visibility()
        elif watched is self._host and event_type == QEvent.Type.WindowDeactivate:
            if self._hover_pos is not None or self._drag is not None:
                self._end_drag()
                self._hover_pos = None
                self._last_global_cursor = None
                self._start_animation()
        elif (event_type == QEvent.Type.MouseMove and watched is not self
              and self._active and self._cursor_tracking and not self._reduce_motion
              and not self._inspect_view and self._drag is None):
            if isinstance(watched, QWidget) and watched.window() is self.window() and hasattr(event, "globalPosition"):
                self._hover_pos = QPointF(self.mapFromGlobal(event.globalPosition().toPoint()))
                self._last_global_cursor = QCursor.pos()
                self._start_animation()
        return super().eventFilter(watched, event)

    def _sync_visibility(self) -> None:
        if self._closed:
            return
        active = self.isVisible() and not self.window().isMinimized()
        if active and self._viewport is not None:
            offset = self._viewport.mapFromGlobal(self.mapToGlobal(QPoint()))
            active = self._viewport.rect().intersects(self.rect().translated(offset))
        if active == self._active:
            return
        self._active = active
        if active:
            self._install_app_filter()
            self._restore_thumbnail()
            self.request_frame()
            self._start_animation()
        else:
            self.suspend()

    def enterEvent(self, event) -> None:
        if self.hasMouseTracking():
            self._hover_pos = event.position()
            self._last_global_cursor = QCursor.pos()
            self._start_animation()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_pos is not None and (not self._cursor_tracking or self._reduce_motion):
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
                self._last_global_cursor = QCursor.pos()
                self._start_animation()
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._end_drag(coast=True)
            position = event.position()
            self._hover_pos = position if self.hasMouseTracking() else None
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
        scale = min(self.width() / PREVIEW_WIDTH, self.height() / PREVIEW_HEIGHT, 1.5)
        width, height = PREVIEW_WIDTH * scale, PREVIEW_HEIGHT * scale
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
