"""Render content text that may need Windows font fallback outside the UI process."""

from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from math import ceil
from multiprocessing import get_context

from PyQt6.QtCore import QObject, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPixmap

from wisc.ui.tasks import ServiceRunner

TEXT_FLAGS = Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine
_IMAGE_FORMAT = QImage.Format.Format_ARGB32_Premultiplied
_worker_app: QGuiApplication | None = None


@dataclass(frozen=True)
class _TextLine:
    text: str
    font: str
    color: str
    width: int
    height: int
    scale: float
    direction: int


def _init_worker() -> None:
    global _worker_app
    _worker_app = QGuiApplication(["Wisc content text"])


def _render_lines(lines: tuple[_TextLine, ...]) -> list[tuple[_TextLine, int, int, bytes]]:
    rendered = []
    for line in lines:
        width, height = ceil(line.width * line.scale), ceil(line.height * line.scale)
        image = QImage(width, height, _IMAGE_FORMAT)
        if image.isNull():
            raise MemoryError("Could not allocate content text image.")
        image.setDevicePixelRatio(line.scale)
        image.fill(Qt.GlobalColor.transparent)
        font = QFont()
        font.fromString(line.font)
        painter = QPainter(image)
        try:
            painter.setFont(font)
            painter.setPen(QColor(line.color))
            painter.setLayoutDirection(Qt.LayoutDirection(line.direction))
            text = painter.fontMetrics().elidedText(line.text, Qt.TextElideMode.ElideRight, line.width)
            painter.drawText(QRect(0, 0, line.width, line.height), TEXT_FLAGS, text)
        finally:
            painter.end()
        pixels = image.constBits().asstring(image.sizeInBytes())
        rendered.append((line, width, height, pixels))
    return rendered


class ContentTextRenderer(QObject):
    """Share a bounded cache and one text worker across the launcher's content lists."""

    ready = pyqtSignal()
    BATCH_SIZE = 16
    MIN_CACHE_BYTES = 12 * 1024 * 1024

    def __init__(self, runner: ServiceRunner):
        super().__init__(runner)
        self._runner = runner
        self._pool: ProcessPoolExecutor | None = None
        self._waiting: dict[_TextLine, None] = {}
        self._cache: OrderedDict[_TextLine, QPixmap] = OrderedDict()
        self._cache_bytes = 0
        self._cache_limit = self.MIN_CACHE_BYTES
        self._working = False
        self._disabled = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._start_batch)
        runner.closing.connect(self._close)

    @classmethod
    def shared(cls, runner: ServiceRunner) -> "ContentTextRenderer":
        renderer = getattr(runner, "_content_text_renderer", None)
        if renderer is None:
            renderer = runner._content_text_renderer = cls(runner)
        return renderer

    def paint(self, painter: QPainter, rect: QRect, text: str, font: QFont, color: str) -> bool:
        if self._disabled:
            return False
        device = painter.device()
        scale = device.devicePixelRatioF()
        line = _TextLine(text, font.toString(), color, rect.width(), rect.height(),
                         scale, painter.layoutDirection().value)
        pixmap = self._cache.get(line)
        if pixmap is not None:
            self._cache.move_to_end(line)
            painter.drawPixmap(rect.topLeft(), pixmap)
            return True
        if not self._working and len(self._waiting) < self.BATCH_SIZE:
            self._waiting[line] = None
            # Fit one viewport of text even on large high-DPI displays.
            self._cache_limit = max(self._cache_limit, ceil(device.width() * device.height() * scale ** 2) * 4)
            if not self._timer.isActive():
                self._timer.start(0)
        painter.fillRect(QRectF(rect.x(), rect.center().y() - 3, min(76, rect.width()), 7),
                         QColor(255, 255, 255, 20))
        return True

    def _start_batch(self) -> None:
        if self._disabled or self._working or not self._waiting:
            return
        batch = tuple(self._waiting)
        self._waiting.clear()
        self._working = True
        try:
            if self._pool is None:
                # Qt's fallback lookup can hold the GIL even in a background thread.
                self._pool = ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn"),
                                                 initializer=_init_worker)
            pool = self._pool
            self._runner.submit(lambda: pool.submit(_render_lines, batch).result(), self._finished, self._failed)
        except (OSError, RuntimeError):
            self._failed()

    def _finished(self, rendered: list[tuple[_TextLine, int, int, bytes]]) -> None:
        self._working = False
        for line, width, height, pixels in rendered:
            image = QImage(pixels, width, height, _IMAGE_FORMAT).copy()
            image.setDevicePixelRatio(line.scale)
            self._cache[line] = QPixmap.fromImage(image)
            self._cache_bytes += len(pixels)
        while self._cache_bytes > self._cache_limit:
            _, evicted = self._cache.popitem(last=False)
            self._cache_bytes -= evicted.width() * evicted.height() * 4
        self.ready.emit()

    def _failed(self, _error: Exception | None = None) -> None:
        self._close()
        self.ready.emit()

    def _close(self) -> None:
        self._disabled = True
        self._timer.stop()
        self._waiting.clear()
        self._cache.clear()
        self._cache_bytes = 0
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
