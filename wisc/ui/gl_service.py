"""Lazy offscreen OpenGL renderer shared by the launcher's GPU previews."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
from typing import Any

from PyQt6 import sip
from PyQt6.QtCore import QMetaObject, QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication, QImage, QOffscreenSurface, QOpenGLContext, QSurfaceFormat
from PyQt6.QtOpenGL import (
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLFunctions_2_0,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLVersionFunctionsFactory,
    QOpenGLVersionProfile,
)

from wisc.ui import performance

_IDLE_EVICT_MS = 8000
_MAX_POOLED_FBOS = 2
_MAX_FBO_BYTES = 8 * 1024 * 1024
_MAX_TARGET_PIXELS = 1024 * 1024
_MAX_PROGRAMS = 16
_FBOKey = tuple[int, int, bool]


def _fbo_bytes(key: _FBOKey) -> int:
    width, height, depth = key
    return width * height * (8 if depth else 4)  # RGBA8 and up to 4 bytes for depth.


class GLRenderContext:
    """GPU objects owned by the worker, with a budget for borrowed and cached targets."""

    def __init__(self, gl: QOpenGLFunctions_2_0) -> None:
        self.gl = gl
        self._programs: OrderedDict[str, QOpenGLShaderProgram] = OrderedDict()
        self._fbo_pool: OrderedDict[_FBOKey, QOpenGLFramebufferObject] = OrderedDict()
        self._borrowed: dict[int, tuple[_FBOKey, QOpenGLFramebufferObject]] = {}
        self.framebuffer_bytes = 0

    def get_program(self, key: str, vertex_src: str, fragment_src: str) -> QOpenGLShaderProgram | None:
        program = self._programs.get(key)
        if program is not None:
            self._programs.move_to_end(key)
            return program
        program = QOpenGLShaderProgram()
        if not (
            program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, vertex_src)
            and program.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, fragment_src)
            and program.link()
        ):
            return None
        self._programs[key] = program
        if len(self._programs) > _MAX_PROGRAMS:
            self._programs.popitem(last=False)
        return program

    def _evict_fbo(self, key: _FBOKey) -> None:
        del self._fbo_pool[key]
        self.framebuffer_bytes -= _fbo_bytes(key)

    def acquire_fbo(self, width: int, height: int, *, depth: bool = True) -> QOpenGLFramebufferObject | None:
        key = (max(1, width), max(1, height), depth)
        width, height, _ = key
        if width * height > _MAX_TARGET_PIXELS:
            return None
        fbo = self._fbo_pool.pop(key, None)
        if fbo is None:
            cost = _fbo_bytes(key)
            while self._fbo_pool and self.framebuffer_bytes + cost > _MAX_FBO_BYTES:
                self._evict_fbo(next(iter(self._fbo_pool)))
            if self.framebuffer_bytes + cost > _MAX_FBO_BYTES:
                return None
            fmt = QOpenGLFramebufferObjectFormat()
            if depth:
                fmt.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
            fbo = QOpenGLFramebufferObject(width, height, fmt)
            if not fbo.isValid():
                return None
            self.framebuffer_bytes += cost
        self._borrowed[id(fbo)] = (key, fbo)
        return fbo

    def release_fbo(self, fbo: QOpenGLFramebufferObject) -> None:
        borrowed = self._borrowed.pop(id(fbo), None)
        if borrowed is None:
            return
        key, _ = borrowed
        if key in self._fbo_pool:
            self._evict_fbo(key)
        self._fbo_pool[key] = fbo
        if len(self._fbo_pool) > _MAX_POOLED_FBOS:
            self._evict_fbo(next(iter(self._fbo_pool)))

    def finish_frame(self) -> None:
        # Reclaim any targets still borrowed if a scene exited early.
        for _, fbo in tuple(self._borrowed.values()):
            fbo.release()
            self.release_fbo(fbo)

    def cleanup_all(self) -> None:
        self._borrowed.clear()
        self._fbo_pool.clear()
        self._programs.clear()
        self.framebuffer_bytes = 0


class GLScene:
    """One preview's GPU draw and cleanup, both called with the shared context current."""

    def render(self, ctx: GLRenderContext, payload: Any) -> QImage | None:
        """Draw the scene into a bounded target, setting the GL state it needs."""
        raise NotImplementedError

    def cleanup(self, ctx: GLRenderContext) -> None:
        """Release resources allocated by the scene during rendering."""
        pass


@dataclass(frozen=True)
class _Client:
    scene: GLScene
    frame: Callable[[int, QImage | None], None]
    error: Callable[[int, str], None]
    destroyed_connection: QMetaObject.Connection | None


class _GLWorker(QObject):
    context_created = pyqtSignal(object, str)
    ready = pyqtSignal(str)
    completed = pyqtSignal(object, str, int)
    failed = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self._context: QOpenGLContext | None = None
        self._render_ctx: GLRenderContext | None = None
        self._scenes: dict[int, GLScene] = {}

    @pyqtSlot()
    @performance.timed("gl.create_context")
    def create_context(self) -> None:
        fmt = QSurfaceFormat()
        fmt.setAlphaBufferSize(8)
        fmt.setDepthBufferSize(24)
        context = self._context = QOpenGLContext(self)
        context.setFormat(fmt)
        if context.create():
            self.context_created.emit(context.format(), "")
        else:
            self.context_created.emit(None, "Could not create an OpenGL context.")

    @pyqtSlot(object)
    @performance.timed("gl.bind_surface")
    def bind_surface(self, surface: QOffscreenSurface) -> None:
        if not self._context.makeCurrent(surface):
            self.ready.emit("Could not activate the OpenGL context.")
            return
        profile = QOpenGLVersionProfile()
        profile.setVersion(2, 0)
        gl = QOpenGLVersionFunctionsFactory.get(profile, self._context)
        if gl is None or not gl.initializeOpenGLFunctions():
            self.ready.emit("OpenGL 2.0 functions are unavailable.")
            return
        # The context stays current on this thread until shutdown.
        self._render_ctx = GLRenderContext(gl)
        self.ready.emit("")

    def _cleanup_scene(self, scene: GLScene) -> None:
        try:
            scene.cleanup(self._render_ctx)
        except Exception as error:
            performance.mark("gl.scene_cleanup_failed", error=str(error))

    @pyqtSlot(object, object)
    def process(self, live_clients: set[int] | None, job: tuple[int, GLScene, Any] | None) -> None:
        if not self._context.isValid():
            self.failed.emit("The OpenGL context was lost.")
            return
        if live_clients is not None:
            for client_id in self._scenes.keys() - live_clients:
                self._cleanup_scene(self._scenes.pop(client_id))

        ctx = self._render_ctx
        image, message = None, ""
        if job is not None:
            client_id, scene, payload = job
            self._scenes[client_id] = scene
            try:
                image = self._render(scene, payload)
            except Exception as error:
                message = str(error) or type(error).__name__
            finally:
                ctx.finish_frame()
        self.completed.emit(image, message, ctx.framebuffer_bytes)

    @performance.timed("gl.render_frame")
    def _render(self, scene: GLScene, payload: Any) -> QImage | None:
        return scene.render(self._render_ctx, payload)

    @pyqtSlot()
    @performance.timed("gl.destroy_context")
    def shutdown(self) -> None:
        context = self._context
        if context is not None:
            if QOpenGLContext.currentContext() is context:
                if self._render_ctx is not None:
                    for scene in self._scenes.values():
                        self._cleanup_scene(scene)
                    self._render_ctx.cleanup_all()
                context.doneCurrent()
            self._scenes.clear()
            self._render_ctx = None
            sip.delete(context)
            self._context = None
        QThread.currentThread().quit()


class GLRenderService(QObject):
    """GUI-thread coordinator with one worker and one queued pose per visible client."""

    _bind_surface = pyqtSignal(object)
    _process = pyqtSignal(object, object)
    _stop = pyqtSignal()

    def __init__(self, parent: QObject | None = None, *, idle_ms: int = _IDLE_EVICT_MS) -> None:
        super().__init__(parent)
        self._ids = count(1)
        self._clients: dict[int, _Client] = {}
        self._pending: dict[int, tuple[int, Any]] = {}
        self._in_flight: tuple[int, int] | None = None
        self._cleanup_needed = False
        self._busy = False
        self._ready = False
        self._stopping = False
        self._unavailable = False
        self._closed = False
        self._thread: QThread | None = None
        self._worker: _GLWorker | None = None
        self._surface: QOffscreenSurface | None = None
        self.framebuffer_bytes = 0

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(idle_ms)
        self._idle_timer.timeout.connect(self._on_idle_timeout)
        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    @property
    def is_available(self) -> bool:
        return not self._unavailable and not self._closed

    def register_client(self, scene: GLScene, on_frame: Callable[[int, QImage | None], None],
                        on_error: Callable[[int, str], None], *, owner: QObject | None = None) -> int | None:
        """Register a visible scene. Its resources are released on unregister."""
        if not self.is_available:
            return None
        client_id = next(self._ids)
        connection = None if owner is None else owner.destroyed.connect(lambda: self.unregister_client(client_id))
        self._clients[client_id] = _Client(scene, on_frame, on_error, connection)
        self._idle_timer.stop()
        return client_id

    def unregister_client(self, client_id: int | None) -> None:
        client = self._clients.pop(client_id, None)
        if client is None:
            return
        if client.destroyed_connection is not None:
            QObject.disconnect(client.destroyed_connection)
        self._pending.pop(client_id, None)
        if self._ready:
            self._cleanup_needed = True
            self._pump()
        if not self._clients and self._thread is not None and not self._stopping:
            self._idle_timer.start()

    def request_render(self, client_id: int, generation: int, payload: Any) -> bool:
        if not self.is_available or client_id not in self._clients:
            return False
        # Updating an existing entry keeps its turn in the queue.
        self._pending[client_id] = (generation, payload)
        if self._thread is None:
            self._start_worker()
        self._pump()
        return True

    def _start_worker(self) -> None:
        thread = self._thread = QThread(self)
        thread.setObjectName("Wisc OpenGL")
        worker = self._worker = _GLWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.create_context)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        worker.context_created.connect(self._on_context_created)
        worker.ready.connect(self._on_ready)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        self._bind_surface.connect(worker.bind_surface)
        self._process.connect(worker.process)
        self._stop.connect(worker.shutdown)
        thread.start()

    @pyqtSlot(object, str)
    @performance.timed("gl.create_surface")
    def _on_context_created(self, fmt: QSurfaceFormat | None, message: str) -> None:
        if self._stopping:
            return
        if message:
            self._on_failed(message)
            return
        if not self._clients:
            self._stop_worker()
            return
        # Some platforms back this with a QWindow. Create and destroy it on the GUI thread.
        surface = self._surface = QOffscreenSurface()
        surface.setFormat(fmt)
        surface.create()
        if surface.isValid():
            self._bind_surface.emit(surface)
        else:
            self._on_failed("Could not create an offscreen OpenGL surface.")

    @pyqtSlot(str)
    def _on_ready(self, message: str) -> None:
        if self._stopping:
            return
        if message:
            self._on_failed(message)
            return
        self._ready = True
        self._pump()

    def _pump(self) -> None:
        if not self._ready or self._busy or not (self._cleanup_needed or self._pending):
            return
        self._busy = True
        live_clients = set(self._clients) if self._cleanup_needed else None
        self._cleanup_needed = False
        job = None
        if self._pending:
            client_id = next(iter(self._pending))
            generation, payload = self._pending.pop(client_id)
            self._in_flight = (client_id, generation)
            job = (client_id, self._clients[client_id].scene, payload)
        self._process.emit(live_clients, job)

    @pyqtSlot(object, str, int)
    def _on_completed(self, image: QImage | None, message: str, framebuffer_bytes: int) -> None:
        if self._stopping:
            return
        self.framebuffer_bytes = framebuffer_bytes
        finished, self._in_flight = self._in_flight, None
        try:
            if finished is not None:
                client_id, generation = finished
                client = self._clients.get(client_id)
                if client is not None:
                    if message:
                        client.error(generation, message)
                    else:
                        client.frame(generation, image)
        finally:
            self._busy = False
            self._pump()

    @pyqtSlot(str)
    def _on_failed(self, message: str) -> None:
        if self._stopping:
            return
        self._unavailable = True
        waiting = {client_id: gen for client_id, (gen, _) in self._pending.items()}
        if self._in_flight is not None:
            client_id, generation = self._in_flight
            waiting.setdefault(client_id, generation)
        self._stop_worker()
        for client_id, generation in waiting.items():
            client = self._clients.get(client_id)
            if client is not None:
                client.error(generation, message)
        for client_id in tuple(self._clients):
            self.unregister_client(client_id)

    def _on_idle_timeout(self) -> None:
        if not self._clients:
            self._stop_worker()

    def _stop_worker(self) -> None:
        if self._thread is None or self._stopping:
            return
        self._idle_timer.stop()
        self._stopping = True
        self._ready = False
        self._stop.emit()

    @pyqtSlot()
    def _on_thread_finished(self) -> None:
        if self.sender() is self._thread:
            self._finish_stop()

    def _finish_stop(self) -> None:
        thread, self._thread = self._thread, None
        self._worker = None
        if self._surface is not None:
            self._surface.destroy()
            self._surface = None
        self.framebuffer_bytes = 0
        self._in_flight = None
        self._cleanup_needed = self._busy = self._stopping = False
        thread.deleteLater()
        if self._pending and self.is_available:
            self._start_worker()

    def shutdown(self) -> None:
        """Drain the worker at application exit. Idle teardown uses the finished signal."""
        if self._closed:
            return
        self._closed = True
        self._idle_timer.stop()
        if self._thread is not None:
            self._stop_worker()
        for client_id in tuple(self._clients):
            self.unregister_client(client_id)
        if self._thread is not None:
            self._thread.wait()
            self._finish_stop()


def get_gl_service() -> GLRenderService:
    """Return the application-owned service without starting the graphics driver."""
    app = QGuiApplication.instance()
    if app is None:
        raise RuntimeError("OpenGL previews require a Qt application.")
    service = getattr(app, "_wisc_gl_service", None)
    if service is None:
        service = app._wisc_gl_service = GLRenderService(app)
    return service
