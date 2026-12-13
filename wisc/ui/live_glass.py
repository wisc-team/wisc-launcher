"""Bounded, event-driven backdrop captures for overlapping Qt surfaces."""

from collections import OrderedDict
from math import ceil

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter, QPaintEvent, QRegion
from PyQt6.QtWidgets import QApplication, QWidget

from wisc.ui import performance, theme
from wisc.ui.components import ArtworkBackground, find_artwork_background
from wisc.ui.images import blur_image
from wisc.ui.tasks import LatestServiceTask, ServiceRunner


def render_backdrop(source: QWidget, region: QRect, scale: float, exclude: QWidget | None = None) -> QImage:
    """Capture the composed scene, excluding the overlay without hiding it."""
    image = QImage(ceil(region.width() * scale), ceil(region.height() * scale),
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor(theme.SURFACE))
    previous_mask = exclude.mask() if exclude is not None else None
    LiveReviewBackdrop._capture_depth += 1
    try:
        if exclude is not None:
            exclude.setMask(QRegion(-2, -2, 1, 1))
        with QPainter(image) as painter:
            painter.scale(image.width() / region.width(), image.height() / region.height())
            source.render(painter, QPoint(), QRegion(region),
                          QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren)
    finally:
        if exclude is not None:
            exclude.setMask(previous_mask)
        LiveReviewBackdrop._capture_depth -= 1
    return image


class LiveReviewBackdrop(QObject):
    """Sample the window under a popup and keep the image anchored to it."""

    # Keep rectangles in source coordinates so moving the popup never moves
    # the sampled pixels with it.
    _samples: OrderedDict["LiveReviewBackdrop", tuple[QImage, QRect]] = OrderedDict()
    _capture_depth = 0

    @property
    def sample(self) -> tuple[QImage, QRect] | None:
        frame = self._samples.get(self)
        if frame is None:
            return None
        image, region = frame
        local = region.translated(-self._source_offset())
        return (image, local) if local.intersects(self._dialog.rect()) else None

    @sample.setter
    def sample(self, value: tuple[QImage, QRect] | None) -> None:
        self._samples.pop(self, None)
        if value is not None:
            image, region = value
            self._samples[self] = image, region.translated(self._source_offset())
            while sum(sample[0].sizeInBytes() for sample in self._samples.values()) > theme.LIVE_GLASS_CACHE_BYTES:
                self._samples.popitem(last=False)

    def __init__(self, dialog: QWidget, source: QWidget, runner: ServiceRunner, *, exclude: QWidget | None = None):
        super().__init__(dialog)
        self._dialog = dialog
        self._source = source
        self._exclude = exclude
        self._artwork = source if isinstance(source, ArtworkBackground) else find_artwork_background(source)
        self._runner = runner
        self._task = LatestServiceTask(runner)
        self._working = self._dirty = self._closed = False
        self._visibility_revision = 0
        self._timer = QTimer(self, interval=80, singleShot=True)
        self._timer.timeout.connect(self._capture)
        QApplication.instance().installEventFilter(self)
        dialog.destroyed.connect(self.close)

    def _source_offset(self) -> QPoint:
        if self._source.isAncestorOf(self._dialog):
            return self._dialog.mapTo(self._source, QPoint())
        return self._source.mapFromGlobal(self._dialog.mapToGlobal(QPoint()))

    def _blur_radius(self) -> int:
        appearance = self._artwork.appearance if self._artwork is not None else theme.DEFAULT_APPEARANCE
        return appearance.blur_radius

    def _capture_region(self, padding: int) -> QRect:
        bounds = QRect(self._source_offset(), self._dialog.size())
        return bounds.adjusted(-padding, -padding, padding, padding).intersected(self._source.rect())

    def _discard(self) -> None:
        self._visibility_revision += 1
        self._timer.stop()
        self._dirty = False
        self.sample = None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._closed or LiveReviewBackdrop._capture_depth:
            return False
        kind = event.type()
        # Moving the native window does not move an embedded overlay relative
        # to its page. Keep the existing sample throughout native dragging.
        if (watched is self._source and kind == QEvent.Type.Move
                and self._source.isAncestorOf(self._dialog)):
            return False
        if self._exclude is not None and isinstance(watched, QWidget) and (watched is self._exclude or self._exclude.isAncestorOf(watched)) and kind == QEvent.Type.Paint:
            return False
        if watched is self._dialog and kind == QEvent.Type.Hide:
            self._discard()
        elif watched is self._source and kind == QEvent.Type.Hide:
            self._discard()
            if self._dialog.isVisible():
                self._dialog.update()
        elif watched is self._dialog and kind == QEvent.Type.Show:
            if not self._prime():
                self._request()
        elif (kind in (QEvent.Type.Show, QEvent.Type.Move, QEvent.Type.Resize)
              and watched in (self._dialog, self._source) and self._dialog.isVisible()):
            self._visibility_revision += 1
            self.sample = None
            self._dialog.update()
            self._request()
        elif (kind == QEvent.Type.Paint and isinstance(event, QPaintEvent) and isinstance(watched, QWidget)
              and (watched is self._source or self._source.isAncestorOf(watched))
              and watched.window() is self._source.window() and self._dialog.isVisible()):
            damage = event.region().translated(watched.mapTo(self._source, QPoint()))
            if damage.intersects(self._capture_region(ceil(self._blur_radius() * 3))):
                self._request()
        return False

    def _request(self) -> None:
        if self._closed or not self._dialog.isVisible():
            return
        self._dirty = True
        if not self._working and not self._timer.isActive():
            self._timer.start()

    @performance.timed("glass.capture")
    def _render_source(self) -> tuple[QImage, QRect, float] | None:
        if self._runner._closed or not self._source.isVisible():
            return None
        radius = max(theme.DIALOG_BLUR_MIN, self._blur_radius()) if self._exclude is not None else self._blur_radius()
        padding = ceil(radius * 3) + theme.LIVE_GLASS_MOTION_PADDING
        region = self._capture_region(padding)
        if region.isEmpty():
            return None
        scale = min(0.75, theme.LIVE_GLASS_MAX_SIDE / max(region.width(), region.height()))
        image = render_backdrop(self._source, region, scale, self._exclude)
        return image, region, radius * scale

    def _publish(self, image: QImage, region: QRect) -> bool:
        local = region.translated(-self._source_offset())
        if image.isNull() or not local.intersects(self._dialog.rect()):
            return False
        self.sample = image, local
        self._dialog.update()
        return self.sample is not None

    def _prime(self) -> bool:
        # The first visible frame needs a sample. Only this bounded first
        # image is blurred here; refreshes are handled by the service worker.
        try:
            capture = self._render_source()
            if capture is not None:
                image, region, radius = capture
                if self._publish(blur_image(image, radius), region):
                    self._timer.stop()
                    self._dirty = False
                    return True
        except (MemoryError, OSError, RuntimeError, ValueError):
            pass
        return False

    def _capture(self) -> None:
        if self._closed or self._working or not self._dialog.isVisible():
            return
        self._dirty = False
        capture = self._render_source()
        if capture is None:
            return
        image, region, radius = capture
        self._working = True
        revision = self._visibility_revision

        def complete(result: QImage | None) -> None:
            self._working = False
            if (not self._closed and self._dialog.isVisible() and revision == self._visibility_revision
                    and result is not None):
                # A newer paint requests another capture, but this frame is
                # still useful wherever it covers the visible popup.
                self._publish(result, region)
            if self._dirty:
                self._request()

        self._task.submit(lambda: blur_image(image, radius), complete, lambda _error: complete(None))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._discard()
        self._task.close()
