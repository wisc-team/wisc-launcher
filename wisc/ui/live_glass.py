"""A small, optional live backdrop for native content review dialogs."""

from math import ceil

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QTimer, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QRegion
from PyQt6.QtWidgets import QWidget

from wisc.ui import performance, theme
from wisc.ui.components import ArtworkBackground
from wisc.ui.images import blur_image
from wisc.ui.tasks import LatestServiceTask, ServiceRunner


class LiveReviewBackdrop(QObject):
    """Refresh the sampled region when the launcher paints under the dialog."""

    def __init__(self, dialog: QWidget, source: ArtworkBackground, runner: ServiceRunner):
        super().__init__(dialog)
        self._dialog = dialog
        self._source = source
        self._window = source.window()
        self._runner = runner
        self._task = LatestServiceTask(runner)
        self.sample: tuple[QImage, QRect] | None = None
        self._working = self._dirty = self._closed = False
        self._geometry_revision = 0
        self._timer = QTimer(self, interval=80, singleShot=True)
        self._timer.timeout.connect(self._capture)
        self._dialog.installEventFilter(self)
        self._window.installEventFilter(self)
        dialog.destroyed.connect(self._task.close)

    def eventFilter(self, watched, event) -> bool:
        kind = event.type()
        if watched is self._dialog and kind == QEvent.Type.Hide:
            self._geometry_revision += 1
            self._timer.stop()
            self.sample = None
        elif kind in (QEvent.Type.Show, QEvent.Type.Move, QEvent.Type.Resize):
            self._geometry_revision += 1
            self.sample = None
            self._request()
        elif watched is self._window and kind == QEvent.Type.UpdateRequest:
            self._request()
        return False

    def _request(self) -> None:
        if self._closed or not self._dialog.isVisible():
            return
        self._dirty = True
        if not self._working and not self._timer.isActive():
            self._timer.start()

    @performance.timed("glass.capture")
    def _capture(self) -> None:
        if self._closed or self._runner._closed or not self._dialog.isVisible() or not self._source.isVisible():
            return
        offset = self._source.mapFromGlobal(self._dialog.mapToGlobal(QPoint()))
        radius = self._source.appearance.blur_radius
        padding = ceil(radius * 3)
        region = QRect(offset, self._dialog.size()).adjusted(-padding, -padding, padding, padding)
        region = region.intersected(self._source.rect())
        if region.isEmpty():
            return
        scale = min(0.75, 640 / max(region.width(), region.height()))
        image = QImage(ceil(region.width() * scale), ceil(region.height() * scale),
                       QImage.Format.Format_ARGB32_Premultiplied)
        if image.isNull():
            return
        image.fill(QColor(theme.SURFACE))
        self._working = True
        self._dirty = False
        painter = QPainter(image)
        try:
            painter.scale(scale, scale)
            self._source.render(
                painter, QPoint(), QRegion(region),
                QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren,
            )
        finally:
            painter.end()

        revision = self._geometry_revision
        destination = region.translated(-offset)

        def complete(result: QImage | None) -> None:
            self._working = False
            if revision == self._geometry_revision and result is not None and not result.isNull():
                self.sample = result, destination
                self._dialog.update()
            if self._dirty:
                self._request()

        self._task.submit(lambda: blur_image(image, radius * scale), complete, lambda _error: complete(None))

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        self.sample = None
        self._task.close()
        self._window.removeEventFilter(self)
