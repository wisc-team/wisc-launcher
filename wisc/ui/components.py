"""Artwork and compact controls shared by the new Qt frontend."""

import time
from functools import lru_cache
from math import ceil, exp, hypot
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QElapsedTimer, QEvent, QObject, QParallelAnimationGroup,
    QPoint, QPointF, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QIcon, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPalette,
    QPen, QPixmap, QRadialGradient, QRegion,
)
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractScrollArea, QApplication, QComboBox, QFrame, QGraphicsBlurEffect,
    QGraphicsOpacityEffect, QGraphicsPixmapItem, QGraphicsScene, QHBoxLayout, QLabel, QLineEdit, QListView, QMenu,
    QPushButton, QScrollArea, QScrollBar, QSizePolicy, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget,
)

from wisc.core.paths import ASSETS_DIR
from wisc.core.themes import DEFAULT_SCROLL_DISTANCE, SCROLL_DISTANCE_STEPS
from wisc.ui import performance, theme
from wisc.ui.theme import GLASS_OPACITY, MUTED, SURFACE, TEXT, ui_font

if TYPE_CHECKING:
    from wisc.ui.images import ContentImages


@lru_cache(maxsize=2)
def artwork_image(path: str) -> QPixmap:
    """Full-size decoded image for the selected profile background."""
    return QPixmap(path)


@lru_cache(maxsize=4)
def frosted_image(path: str, radius: int = theme.DEFAULT_APPEARANCE.blur_radius) -> QPixmap:
    """Blur artwork for standalone backgrounds without an image worker."""
    from wisc.ui.images import blur_artwork

    image = artwork_image(path)
    if image.isNull():
        return image
    limit = theme.ARTWORK_BLUR_LIMIT
    if max(image.width(), image.height()) > limit:
        image = image.scaled(limit, limit, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return QPixmap.fromImage(blur_artwork(image.toImage(), radius))


@lru_cache(maxsize=8)
def card_artwork_thumbnail(path: str) -> QPixmap:
    """Card-sized artwork thumbnail (max 480x270), saving ~14MB RAM per profile."""
    reader = QImageReader(path)
    orig = reader.size()
    if orig.isValid() and orig.width() > 480:
        reader.setScaledSize(orig.scaled(480, 270, Qt.AspectRatioMode.KeepAspectRatio))
    img = reader.read()
    return QPixmap.fromImage(img)


@lru_cache(maxsize=8)
def card_frosted_thumbnail(path: str) -> QPixmap:
    """Card-sized blurred artwork thumbnail for the caption."""
    source = Path(path)
    bundled = source.parent / "blurred" / source.name
    if bundled.is_file():
        return card_artwork_thumbnail(str(bundled))
    return card_artwork_thumbnail(path)


def asset_icon(path: Path, color: str | None = None) -> QIcon:
    return _asset_icon(str(path), color, QApplication.instance().devicePixelRatio())


@lru_cache(maxsize=64)
def _asset_icon(source: str, color: str | None, scale: float) -> QIcon:
    path = Path(source)
    if path.suffix.lower() == ".svg":
        if not color:
            return QIcon(str(path))
        image = QIcon(str(path)).pixmap(QSize(24, 24), scale)
    else:
        image = QPixmap(str(path))
    if color and not image.isNull():
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(image.rect(), QColor(color))
        painter.end()
    return QIcon(image)


def draw_cover(painter: QPainter, image: QPixmap, target: QRectF) -> None:
    if image.isNull() or target.width() <= 0 or target.height() <= 0:
        return
    scale = max(target.width() / image.width(), target.height() / image.height())
    width, height = target.width() / scale, target.height() / scale
    source = QRectF((image.width() - width) / 2, (image.height() - height) / 2, width, height)
    painter.drawPixmap(target, image, source)


def text_label(text: str, size: int, *, bold: bool = False, muted: bool = False,
               pixel: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(ui_font(size, bold=bold, pixel=pixel))
    label.setProperty("muted", muted)
    return label


def played_ago(timestamp: float | None) -> str:
    """Compact relative time for a profile's last launch."""
    if not timestamp:
        return ""
    delta = max(0.0, time.time() - float(timestamp))
    if delta < 90:
        return "played just now"
    if delta < 3600:
        return f"played {int(delta // 60)}m ago"
    if delta < 86400:
        return f"played {int(delta // 3600)}h ago"
    return f"played {int(delta // 86400)}d ago"


class ArtworkBackground(QWidget):
    """Shared artwork with strong Home shading and gentle fades on feature pages."""

    bottom_inset_changed = pyqtSignal(int)
    reduce_motion_changed = pyqtSignal(bool)

    def __init__(self, artwork: Path, parent: QWidget | None = None, *,
                 images: "ContentImages | None" = None):
        super().__init__(parent)
        self._artwork = str(artwork)
        self.appearance = theme.DEFAULT_APPEARANCE
        self._frosted = False
        self._frost_progress = 0.0
        self._frost_anim = QVariantAnimation(self)
        self._frost_anim.setDuration(380)
        self._frost_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._frost_anim.valueChanged.connect(self._on_frost_step)
        self._artwork_prev_frames: dict[bool | str, QPixmap] = {}
        self._artwork_progress = 1.0
        self._artwork_anim = QVariantAnimation(self)
        self._artwork_anim.setDuration(240)
        self._artwork_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._artwork_anim.valueChanged.connect(self._on_artwork_step)
        self._home_shading = True
        self._frame_key: tuple[int, int, float, bool] | None = None
        self._frames: dict[bool | str, QPixmap] = {}
        self._images = images
        self._displayed_artwork = self._artwork
        self._artwork_images: dict[bool | str, QPixmap | None] = {}
        self._artwork_revision = 0
        self.bottom_inset = 0
        self._resize_refresh = QTimer(self)
        self._resize_refresh.setSingleShot(True)
        self._resize_refresh.setInterval(90)
        self._resize_refresh.timeout.connect(self._refresh_artwork_images)
        if images is not None:
            images.ready.connect(self._refresh_artwork_images)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._images is not None and self.isVisible():
            self._resize_refresh.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._images is not None:
            self._refresh_artwork_images()

    def _refresh_artwork_images(self, ready_key: str | None = None) -> None:
        images = self._images
        if images is None:
            return
        scale = self.devicePixelRatioF()
        limit = tuple(min(2560, max(256, ceil(side * scale / 256) * 256))
                      for side in (self.width(), self.height()))
        blur_limit = min(max(limit), theme.ARTWORK_BLUR_LIMIT)
        blur = self.appearance.blur_radius
        sharp_key = images.key(self._artwork, limit)
        soft_key = images.key(self._artwork, blur_limit, blur=blur)
        page_blur = max(1, round(blur * theme.PAGE_BLUR_STRENGTH))
        page_key = images.key(self._artwork, blur_limit, blur=page_blur)
        if ready_key is not None and ready_key not in (sharp_key, soft_key, page_key):
            return
        sharp = images.get(self._artwork, limit)
        soft = images.get(self._artwork, blur_limit, blur=blur)
        page = images.get(self._artwork, blur_limit, blur=page_blur)
        # Swap the cover and its glass rendition together so a slow decode
        # leaves the existing composition available for painting and resizing.
        if (sharp is None and not images.has_failed(sharp_key)) or (
            soft is None and not images.has_failed(soft_key)
        ) or (
            page is None and not images.has_failed(page_key)
        ):
            return
        artwork_images = {
            False: sharp if sharp is not None else soft,
            True: soft if soft is not None else sharp,
            "page": page if page is not None else soft,
        }
        if self._displayed_artwork != self._artwork:
            self._displayed_artwork = self._artwork
            self._start_artwork_fade()
        elif artwork_images == self._artwork_images:
            return
        self._artwork_images = artwork_images
        self._frames.clear()
        self._artwork_revision += 1
        self.update()

    def set_appearance(self, appearance: theme.GlassAppearance) -> None:
        previous = self.appearance
        if previous == appearance:
            return
        self.appearance = appearance
        if previous.reduce_motion != appearance.reduce_motion:
            self.reduce_motion_changed.emit(appearance.reduce_motion)
        if previous.blur_radius != appearance.blur_radius:
            self._frames.pop("page_glass", None)
            if self._images is None:
                self._frames.pop(True, None)
                self._frames.pop("page", None)
                self._artwork_revision += 1
            elif self.isVisible():
                self._refresh_artwork_images()
        if appearance.reduce_motion:
            self._frost_anim.stop()
            self._on_frost_step(float(self._frosted))
            self._artwork_anim.stop()
            self._on_artwork_step(1.0)
        self.update()
        for child in self.findChildren(QWidget):
            if child.isVisible():
                child.update()

    @property
    def artwork_revision(self) -> int:
        """Monotonic counter incremented whenever the displayed artwork frame changes."""
        return self._artwork_revision

    def set_bottom_inset(self, inset: int) -> None:
        if self.bottom_inset != inset:
            self.bottom_inset = inset
            self.bottom_inset_changed.emit(inset)

    @property
    def is_fading(self) -> bool:
        """True while crossfading between two profile artworks."""
        return self._artwork_progress < 1.0 and bool(self._artwork_prev_frames)

    def _on_frost_step(self, value: object) -> None:
        self._frost_progress = float(value)
        if self._frost_progress >= 1.0:
            self._frames.pop(False, None)
        self.update()
        for child in self.findChildren(QWidget):
            if child.property("chromeSurface") and child.isVisible():
                child.update()
        for child in self.findChildren(_ViewportFadeOverlay):
            if child.isVisible():
                child.update()

    def invalidate_frames(self) -> None:
        """Clear cached backdrop frames (for example after a theme color change)."""
        self._frames.clear()
        self._artwork_revision += 1
        self.update()

    def set_frosted(self, frosted: bool, *, animate: bool = True) -> None:
        target = float(frosted)
        if self._frosted == frosted and (animate or self._frost_progress == target):
            return
        self._frosted = frosted
        self._frost_anim.stop()
        if not animate or self.appearance.reduce_motion:
            self._on_frost_step(target)
            return
        self._frost_anim.setStartValue(self._frost_progress)
        self._frost_anim.setEndValue(target)
        self._frost_anim.start()

    def set_home_shading(self, enabled: bool) -> None:
        if self._home_shading != enabled:
            self._home_shading = enabled
            self._frames.clear()
            self._artwork_revision += 1
            self.update()
            for child in self.findChildren(QWidget):
                if child.isVisible():
                    child.update()

    def _on_artwork_step(self, value: object) -> None:
        self._artwork_progress = float(value)
        if self._artwork_progress >= 1.0:
            self._artwork_prev_frames.clear()
        self.update()

    def set_artwork(self, artwork: Path) -> None:
        source = str(artwork)
        if source == self._artwork:
            return
        self._artwork = source
        if self._images is None:
            self._displayed_artwork = source
            self._start_artwork_fade()
            self._frames.clear()
            self._artwork_revision += 1
            self.update()
        else:
            self._refresh_artwork_images()

    def _start_artwork_fade(self) -> None:
        prev_frames = {
            k: v for k, v in self._frames.items()
            if v is not None and not v.isNull()
        }
        self._artwork_anim.stop()
        if not prev_frames or self.appearance.reduce_motion:
            self._artwork_prev_frames.clear()
            self._artwork_progress = 1.0
            return
        self._artwork_prev_frames = prev_frames
        self._artwork_progress = 0.0
        self._artwork_anim.setStartValue(0.0)
        self._artwork_anim.setEndValue(1.0)
        self._artwork_anim.start()

    def paint_current_artwork(self, painter: QPainter, *, for_glass: bool = False) -> None:
        page = "page_glass" if for_glass else "page"
        if self._frost_progress >= 1.0:
            self.paint_artwork(painter, frosted=page)
            return
        self.paint_artwork(painter, frosted=for_glass)
        if self._frost_progress > 0.0:
            painter.save()
            painter.setOpacity(painter.opacity() * self._frost_progress)
            self.paint_artwork(painter, frosted=page)
            painter.restore()

    @performance.timed("backdrop.paint")
    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        self.paint_current_artwork(painter)

    def _artwork_frame(self, frosted: bool | str) -> QPixmap:
        key = (self.width(), self.height(), self.devicePixelRatioF(), self._home_shading)
        if key != self._frame_key:
            self._frame_key = key
            self._frames.clear()
        if (frame := self._frames.get(frosted)) is not None:
            return frame

        if frosted == "page_glass":
            from wisc.ui.images import blur_image

            # Blur the painted page, including its fade into the opaque theme
            # background. Sampling the cover directly bypasses that layer.
            page = self._artwork_frame("page")
            scale = page.devicePixelRatio()
            image = blur_image(page.toImage(), self.appearance.blur_radius * scale)
            frame = QPixmap.fromImage(image)
            frame.setDevicePixelRatio(scale)
        else:
            scale = self.devicePixelRatioF()
            if frosted:
                limit = theme.PAGE_BLUR_LIMIT if frosted == "page" else theme.ARTWORK_BLUR_LIMIT
                scale = min(scale, limit / max(self.width(), self.height(), 1))
            frame = QPixmap(max(1, ceil(self.width() * scale)), max(1, ceil(self.height() * scale)))
            frame.setDevicePixelRatio(scale)
            frame.fill(QColor(SURFACE))
            if not frame.isNull():
                with QPainter(frame) as composition:
                    composition.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    self._compose_artwork(composition, frosted=frosted)
        self._frames[frosted] = frame
        return frame

    def paint_artwork(self, painter: QPainter, *, frosted: bool | str = False) -> None:
        """Reuse one opaque frame per size/DPR for each backdrop layer."""
        frame = self._artwork_frame(frosted)
        if frosted or frame.size() != self.size():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._artwork_progress < 1.0 and self._artwork_prev_frames:
            prev = self._artwork_prev_frames.get(frosted)
            if prev is None and frosted == "page_glass":
                prev = self._artwork_prev_frames.get("page")
            prev = (
                prev or self._artwork_prev_frames.get(self._frosted)
                or self._artwork_prev_frames.get(False)
                or self._artwork_prev_frames.get(True)
            )
            if prev is not None and not prev.isNull():
                painter.drawPixmap(self.rect(), prev)
                painter.save()
                painter.setOpacity(painter.opacity() * self._artwork_progress)
                painter.drawPixmap(self.rect(), frame)
                painter.restore()
                return
        painter.drawPixmap(self.rect(), frame)

    def _compose_artwork(self, painter: QPainter, *, frosted: bool | str) -> None:
        bounds = QRectF(self.rect())
        if self._images is None:
            image = (
                frosted_image(self._artwork, max(1, round(self.appearance.blur_radius * theme.PAGE_BLUR_STRENGTH))
                              if frosted == "page" else self.appearance.blur_radius)
                if frosted else artwork_image(self._artwork)
            )
        else:
            image = self._artwork_images.get(True if frosted == "home_chrome" else frosted)
        if image is not None:
            draw_cover(painter, image, bounds)
        if frosted == "home_chrome":
            # Retain the top of the previous page-glass tint across both bars,
            # without the page's fade to an opaque background down the rail.
            painter.fillRect(bounds, theme.with_alpha(QColor(theme.ACTIVE_BG), theme.HOME_CHROME_TINT_ALPHA))
        elif frosted == "page":
            # Secondary pages: show blurred artwork at the top, fading smoothly into
            # a near-black opaque base with a subtle theme undertone.
            raw_bg = QColor(theme.ACTIVE_BG)
            bg = QColor(
                round(4 + (raw_bg.red() - 4) * 0.35),
                round(4 + (raw_bg.green() - 4) * 0.35),
                round(5 + (raw_bg.blue() - 5) * 0.35),
            )
            fade = QLinearGradient(bounds.topLeft(), bounds.bottomLeft())
            fade.setColorAt(0.0, theme.with_alpha(bg, 90))
            fade.setColorAt(0.22, theme.with_alpha(bg, 198))
            fade.setColorAt(0.42, theme.with_alpha(bg, 255))
            fade.setColorAt(1.0, theme.with_alpha(bg, 255))
            painter.fillRect(bounds, fade)
        elif frosted:
            # Home frosted sampling: neutral dark wash preserving artwork hue.
            wash = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
            for stop, alpha in theme.FROSTED_BACKDROP_TINT:
                wash.setColorAt(stop, QColor(0, 0, 0, alpha))
            painter.fillRect(bounds, wash)


def _rounded_rect_path(bounds: QRectF, radius: float | tuple[float, float, float, float]) -> QPainterPath:
    path = QPainterPath()
    if not isinstance(radius, tuple):
        path.addRoundedRect(bounds, radius, radius)
        return path
    tl, tr, br, bl = radius
    x, y, w, h = bounds.x(), bounds.y(), bounds.width(), bounds.height()
    r_max = min(w, h) / 2.0
    tl, tr, br, bl = min(tl, r_max), min(tr, r_max), min(br, r_max), min(bl, r_max)
    path.moveTo(x + tl, y)
    path.lineTo(x + w - tr, y)
    if tr > 0:
        path.arcTo(x + w - 2 * tr, y, 2 * tr, 2 * tr, 90, -90)
    path.lineTo(x + w, y + h - br)
    if br > 0:
        path.arcTo(x + w - 2 * br, y + h - 2 * br, 2 * br, 2 * br, 0, -90)
    path.lineTo(x + bl, y + h)
    if bl > 0:
        path.arcTo(x, y + h - 2 * bl, 2 * bl, 2 * bl, 270, -90)
    path.lineTo(x, y + tl)
    if tl > 0:
        path.arcTo(x, y, 2 * tl, 2 * tl, 180, -90)
    path.closeSubpath()
    return path


def find_artwork_background(widget: QWidget) -> ArtworkBackground | None:
    """Return the enclosing ArtworkBackground for ``widget``, if any."""
    source = widget.parentWidget()
    while source is not None and not isinstance(source, ArtworkBackground):
        central_widget = getattr(source, "centralWidget", None)
        if callable(central_widget) and isinstance(central_widget(), ArtworkBackground):
            return central_widget()
        source = source.parentWidget()
    return source if isinstance(source, ArtworkBackground) else None


def reduced_motion(widget: QWidget) -> bool:
    background = find_artwork_background(widget)
    return background is not None and background.appearance.reduce_motion


def _inset_radius(
    radius: float | tuple[float, float, float, float],
    inset: float,
) -> float | tuple[float, float, float, float]:
    if isinstance(radius, tuple):
        return tuple(max(0.0, float(value) - inset) for value in radius)
    return max(0.0, float(radius) - inset)


def paint_glass_border(
    painter: QPainter,
    bounds: QRectF,
    radius: float | tuple[float, float, float, float],
    *,
    color: QColor | None = None,
    width: float | None = None,
) -> None:
    """Draw a crisp inner border along a rounded glass surface."""
    stroke_width = theme.BORDER_WIDTH if width is None else float(width)
    if stroke_width <= 0.0 or bounds.width() <= stroke_width or bounds.height() <= stroke_width:
        return
    inset = stroke_width * 0.5
    border_bounds = bounds.adjusted(inset, inset, -inset, -inset)
    border_path = _rounded_rect_path(border_bounds, _inset_radius(radius, inset))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(color or theme.glass_border_color(), stroke_width))
    painter.drawPath(border_path)
    painter.restore()


def paint_glass(widget: QWidget, painter: QPainter, *,
                radius: float | tuple[float, float, float, float] = theme.RADIUS_BUTTON,
                opacity: float = GLASS_OPACITY, bounds: QRectF | None = None,
                layer: tuple[QImage, QRect] | None = None,
                border: bool = True) -> None:
    """Sample the shared backdrop in window coordinates; keep children sharp."""
    source = find_artwork_background(widget)
    appearance = source.appearance if source is not None else theme.DEFAULT_APPEARANCE
    bounds = QRectF(widget.rect()) if bounds is None else bounds
    scaled_radius = appearance.radius(radius) if source is not None else theme.scaled_radius(radius)
    clip = _rounded_rect_path(bounds, scaled_radius)
    painter.save()
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
    painter.fillRect(bounds, QColor(theme.ACTIVE_BG))
    # The page backdrop also covers areas outside a popup's live capture.
    if source is not None and (layer is None or not QRectF(layer[1]).contains(bounds)):
        origin = source.mapFromGlobal(widget.mapToGlobal(QPoint(0, 0)))
        painter.translate(-origin.x(), -origin.y())
        if widget.property("chromeSurface"):
            source.paint_artwork(painter, frosted="home_chrome")
            painter.save()
            painter.setOpacity(painter.opacity() * source._frost_progress)
            source.paint_artwork(painter, frosted="page_glass")
            painter.restore()
        elif widget.property("glassOverArtwork"):
            source.paint_artwork(painter, frosted=True)
        else:
            source.paint_current_artwork(painter, for_glass=True)
        painter.translate(origin.x(), origin.y())
    if layer is not None:
        image, region = layer
        painter.drawImage(QRectF(region), image)
    tint = QColor(theme.ACTIVE_SURFACE)
    # Keep real frosted blur visible underneath while providing a rich, very opaque surface
    # controlled by the user's Glass opacity setting.
    tint.setAlphaF(min(0.88, theme.GLASS_TINT_BASE + theme.GLASS_TINT_RANGE * appearance.opacity(opacity)))
    painter.fillRect(bounds, tint)
    painter.restore()
    if border:
        border_width = source.appearance.border_width if source is not None else theme.BORDER_WIDTH
        paint_glass_border(painter, bounds, scaled_radius, width=border_width)


def paint_inset_glass(widget: QWidget, painter: QPainter, *,
                      radius: float | tuple[float, float, float, float],
                      opacity: float = theme.GLASS_INSET_OPACITY, bounds: QRectF | None = None,
                      border: bool = True) -> None:
    """Give a control contrast over the glass its parent has already painted."""
    source = find_artwork_background(widget)
    appearance = source.appearance if source is not None else theme.DEFAULT_APPEARANCE
    bounds = QRectF(widget.rect()) if bounds is None else bounds
    scaled_radius = appearance.radius(radius) if source is not None else theme.scaled_radius(radius)
    tint = QColor(TEXT)
    tint.setAlphaF(opacity)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(_rounded_rect_path(bounds, scaled_radius), tint)
    painter.restore()
    if border:
        border_width = source.appearance.border_width if source is not None else theme.BORDER_WIDTH
        paint_glass_border(
            painter,
            bounds,
            scaled_radius,
            color=theme.glass_border_color(theme.GLASS_INSET_BORDER_ALPHA),
            width=border_width,
        )


def draw_edge_glow(
    painter: QPainter,
    rect: QRectF,
    *,
    radius: float = 10.0,
    spread: float = 10.0,
    y_offset: float = 0.0,
    max_alpha: int = 44,
    steps: int = 7,
) -> None:
    """Draw a tight dark outer glow that hugs the element's rounded edges and corners."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    base = rect.translated(0.0, y_offset)
    for i in range(steps, 0, -1):
        t = i / float(steps)
        expand = spread * t
        alpha = int(round(max_alpha * ((1.0 - t) ** 1.6 + 0.12)))
        if alpha <= 0:
            continue
        path = QPainterPath()
        path.addRoundedRect(
            base.adjusted(-expand, -expand, expand, expand),
            radius + expand,
            radius + expand,
        )
        painter.setBrush(QColor(0, 0, 0, min(255, alpha)))
        painter.drawPath(path)
    painter.restore()


class HorizontalDivider(QWidget):
    """A flexible, theme-aware rule between labels or grouped rows."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(2)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, event) -> None:
        if theme.BORDER_WIDTH <= 0:
            return
        painter = QPainter(self)
        painter.setPen(QPen(theme.glass_border_color(theme.GLASS_BORDER_ALPHA), theme.BORDER_WIDTH))
        painter.drawLine(QPointF(0, 1), QPointF(self.width(), 1))


class GlassPanel(QWidget):
    def __init__(self, parent: QWidget | None = None, *,
                 radius: float | tuple[float, float, float, float] = theme.RADIUS_PANEL,
                 opacity: float = GLASS_OPACITY,
                 border: bool = True):
        super().__init__(parent)
        self._radius, self._opacity, self._border = radius, opacity, border
        self.setProperty("insetGlassControls", True)

    def paint_surface(self, painter: QPainter) -> None:
        paint_glass(self, painter, radius=self._radius, opacity=self._opacity, border=self._border)

    def paintEvent(self, event) -> None:
        self.paint_surface(QPainter(self))


class PageHeader(QWidget):
    """A fixed title and action line used by the launcher's secondary pages."""

    def __init__(self, title: str, *, height: int | None = None):
        super().__init__()
        if height is None:
            height = theme.HEADER_HEIGHT
        self.setFixedHeight(height)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(12)

        self.title = ElidedLabel(title)
        self.title.setFont(ui_font(theme.FONT_PAGE_TITLE, bold=True))
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._row.addWidget(self.title, 1)

    def add_action(self, widget: QWidget) -> None:
        self._row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)


class BadgePill(QLabel):
    """Compact uppercase pill badge for setting/card status tags (e.g. ACTIVE, RECOMMENDED)."""

    def __init__(self, text: str, *, active: bool = False, parent: QWidget | None = None):
        super().__init__(text.upper(), parent)
        self.setObjectName("badgePill")
        self.setProperty("active", active)
        self.setFixedHeight(theme.BADGE_PILL_HEIGHT)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_active(self, active: bool) -> None:
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()


class IconTile(QWidget):
    """Recessed rounded icon container used on the left of setting and action rows."""

    def __init__(
        self,
        icon_name: str = "",
        *,
        size: int = theme.ICON_TILE_SIZE,
        icon_size: int = theme.ICON_MD,
        color: str = theme.TEXT,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._size = size
        self._icon_size = icon_size
        self._icon_name = icon_name
        self._color = color
        self.setFixedSize(size, size)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._label = QLabel(self)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._label)
        if icon_name:
            self.set_icon(icon_name, color=color)

    def set_icon(self, icon_name: str, *, color: str | None = None) -> None:
        from wisc.ui.icons import ui_pixmap

        self._icon_name = icon_name
        if color is not None:
            self._color = color
        pix = ui_pixmap(icon_name, self._color, self._icon_size)
        if not pix.isNull():
            self._label.setPixmap(pix)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_inset_glass(
            self,
            painter,
            radius=theme.scaled_radius(theme.ICON_TILE_RADIUS),
            opacity=0.06,
            border=True,
        )


class _WidgetHoverFade(QObject):
    """Default 120ms/170ms fade-in/fade-out hover tracker attached lazily to painted widgets."""

    def __init__(self, widget: QWidget):
        super().__init__(widget)
        self._widget = widget
        self.progress = 1.0 if widget.underMouse() and widget.isEnabled() else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_step)
        widget.installEventFilter(self)

    def _on_step(self, value: object) -> None:
        self.progress = float(value)
        self._widget.update()

    def _animate(self, target: float, duration_ms: int) -> None:
        if reduced_motion(self._widget) or not self._widget.isVisible():
            self._anim.stop()
            self.progress = target
            self._widget.update()
            return
        self._anim.stop()
        self._anim.setDuration(duration_ms)
        self._anim.setStartValue(self.progress)
        self._anim.setEndValue(target)
        self._anim.start()

    def eventFilter(self, obj, event) -> bool:
        if obj is self._widget:
            etype = event.type()
            if etype == QEvent.Type.Enter and self._widget.isEnabled():
                self._animate(1.0, 120)
            elif etype in (QEvent.Type.Leave, QEvent.Type.Hide):
                self._animate(0.0, 170)
            elif etype == QEvent.Type.EnabledChange and not self._widget.isEnabled():
                self._animate(0.0, 120)
        return False


def widget_hover_progress(widget: QWidget) -> float:
    """Return a smoothly animated 0.0..1.0 hover progress for any QWidget."""
    tracker = getattr(widget, "_wisc_hover_fade", None)
    if tracker is None:
        tracker = _WidgetHoverFade(widget)
        setattr(widget, "_wisc_hover_fade", tracker)
    return tracker.progress


def paint_glass_control(widget: QWidget, painter: QPainter,
                        radius: float | tuple[float, float, float, float],
                        opacity: float = GLASS_OPACITY, *, pressed: bool = False,
                        border: bool = True, hover_progress: float | None = None) -> None:
    enabled = widget.isEnabled()
    focused = enabled and widget.hasFocus() and bool(widget.property("keyboardFocus"))
    hover = widget_hover_progress(widget) if hover_progress is None else hover_progress
    interaction = (
        theme.GLASS_PRESSED_OPACITY if pressed and enabled
        else theme.GLASS_HOVER_OPACITY * hover if hover > 0.005 and enabled
        else theme.GLASS_FOCUS_OPACITY if focused else 0.0
    )
    parent = widget.parentWidget()
    while parent is not None and not isinstance(parent, ArtworkBackground):
        if parent.property("insetGlassControls"):
            paint_inset_glass(widget, painter, radius=radius, opacity=theme.GLASS_INSET_OPACITY + interaction / 2,
                              border=border)
            break
        parent = parent.parentWidget()
    else:
        paint_glass(widget, painter, radius=radius, opacity=opacity, border=border)
        if interaction:
            paint_inset_glass(widget, painter, radius=radius, opacity=interaction, border=False)
    if focused:
        paint_inset_glass(widget, painter, radius=radius, opacity=theme.GLASS_FOCUS_HIGHLIGHT_OPACITY, border=False)


def _inset_radius(radius: float | tuple[float, float, float, float], inset: float) -> float | tuple[float, float, float, float]:
    if isinstance(radius, tuple):
        return tuple(max(0.0, float(r) - inset) for r in radius)
    return max(0.0, float(radius) - inset)


def paint_accent_surface(widget: QWidget, painter: QPainter, bounds: QRectF, *,
                         radius: float | tuple[float, float, float, float] = theme.RADIUS_BUTTON,
                         accent: QColor | None = None, hovered: bool = False,
                         hover_progress: float | None = None,
                         pressed: bool = False, enabled: bool = True,
                         border: bool = True) -> None:
    """Paint a tactile 3D pop-up accent button (black rim, 3px top highlight, 3.5px bottom bevel)."""
    source = find_artwork_background(widget)
    appearance = source.appearance if source is not None else theme.DEFAULT_APPEARANCE
    scaled_radius = appearance.radius(radius) if source is not None else theme.scaled_radius(radius)
    outer_clip = _rounded_rect_path(bounds, scaled_radius)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)

    if border:
        painter.fillPath(outer_clip, QColor(0, 0, 0))
        inner_bounds = bounds.adjusted(1.0, 1.0, -1.0, -1.0)
        inner_radius = _inset_radius(scaled_radius, 1.0)
        inner_clip = _rounded_rect_path(inner_bounds, inner_radius)
    else:
        inner_bounds = bounds
        inner_radius = scaled_radius
        inner_clip = outer_clip

    if not enabled:
        painter.fillPath(inner_clip, QColor(theme.SURFACE))
        painter.restore()
        return

    base = QColor(accent) if accent is not None else widget.window().palette().color(QPalette.ColorRole.Highlight)
    hp = (1.0 if hovered else 0.0) if hover_progress is None else max(0.0, min(1.0, hover_progress))
    if pressed:
        fill = base.darker(114)
    elif hp > 0.005:
        bright = base.lighter(112)
        fill = QColor(
            round(base.red() + (bright.red() - base.red()) * hp),
            round(base.green() + (bright.green() - base.green()) * hp),
            round(base.blue() + (bright.blue() - base.blue()) * hp),
        )
    else:
        fill = base

    painter.fillPath(inner_clip, fill.darker(106) if pressed else fill)

    if not pressed:
        bottom_band = inner_clip.subtracted(_rounded_rect_path(inner_bounds.adjusted(0.0, -3.5, 0.0, -3.5), inner_radius))
        painter.fillPath(bottom_band, QColor(0, 0, 0, 110))

    painter.restore()


def paint_accent_card(widget: QWidget, painter: QPainter, bounds: QRectF, *,
                      radius: float | tuple[float, float, float, float] = theme.RADIUS_BUTTON,
                      accent: QColor | None = None, border: bool = True,
                      depth: bool = True) -> None:
    """Paint a non-button accented surface with a diagonal two-tone sheen, below depth, and black rim."""
    source = find_artwork_background(widget)
    appearance = source.appearance if source is not None else theme.DEFAULT_APPEARANCE
    scaled_radius = appearance.radius(radius) if source is not None else theme.scaled_radius(radius)
    outer_clip = _rounded_rect_path(bounds, scaled_radius)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)

    if border:
        painter.fillPath(outer_clip, QColor(0, 0, 0))
        inner_bounds = bounds.adjusted(1.0, 1.0, -1.0, -1.0)
        inner_radius = _inset_radius(scaled_radius, 1.0)
        inner_clip = _rounded_rect_path(inner_bounds, inner_radius)
    else:
        inner_bounds = bounds
        inner_radius = scaled_radius
        inner_clip = outer_clip

    base = QColor(accent) if accent is not None else widget.window().palette().color(QPalette.ColorRole.Highlight)
    painter.fillPath(inner_clip, base)

    painter.save()
    painter.setClipPath(inner_clip, Qt.ClipOperation.IntersectClip)
    sheen = QPainterPath()
    sheen.moveTo(inner_bounds.left(), inner_bounds.top())
    sheen.lineTo(inner_bounds.left() + inner_bounds.width() * 0.56, inner_bounds.top())
    sheen.lineTo(inner_bounds.left() + inner_bounds.width() * 0.34, inner_bounds.bottom())
    sheen.lineTo(inner_bounds.left(), inner_bounds.bottom())
    sheen.closeSubpath()
    painter.fillPath(sheen, QColor(255, 255, 255, 26))
    painter.restore()
    if depth:
        bottom_band = inner_clip.subtracted(_rounded_rect_path(inner_bounds.adjusted(0.0, -3.5, 0.0, -3.5), inner_radius))
        painter.fillPath(bottom_band, QColor(0, 0, 0, 110))
    painter.restore()


class HoverFadeTracker(QObject):
    """Per-item smooth fade-in / fade-out hover opacity tracker."""

    def __init__(self, target: QWidget, *, fade_in_ms: int = 120, fade_out_ms: int = 170):
        super().__init__(target)
        self._target = target
        self._fade_in_ms = max(1, fade_in_ms)
        self._fade_out_ms = max(1, fade_out_ms)
        self._active_key: Any = None
        self._alphas: dict[Any, float] = {}
        self._last_tick = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)

    def set_hovered(self, key: Any) -> None:
        if key == self._active_key:
            return
        self._active_key = key
        if reduced_motion(self._target):
            self._timer.stop()
            self._alphas = {key: 1.0} if key is not None else {}
            self._target.update()
            return
        if key is not None and key not in self._alphas:
            self._alphas[key] = 0.0
        if not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()

    def alpha(self, key: Any) -> float:
        return self._alphas.get(key, 0.0)

    def _step(self) -> None:
        now = time.monotonic()
        dt = max(1.0, (now - self._last_tick) * 1000.0)
        self._last_tick = now
        done = []
        still_running = False
        keys = set(self._alphas) | ({self._active_key} if self._active_key is not None else set())
        for key in keys:
            cur = self._alphas.get(key, 0.0)
            if key == self._active_key:
                nxt = min(1.0, cur + dt / self._fade_in_ms)
                if nxt < 1.0:
                    still_running = True
                self._alphas[key] = nxt
            else:
                nxt = max(0.0, cur - dt / self._fade_out_ms)
                if nxt <= 0.0:
                    done.append(key)
                else:
                    still_running = True
                    self._alphas[key] = nxt
        for key in done:
            self._alphas.pop(key, None)
        if not still_running:
            self._timer.stop()
        self._target.update()


class GlassButton(QPushButton):
    """Standard button interaction over a shared, frosted background."""

    def __init__(self, text: str = "", parent: QWidget | None = None, *,
                 radius: float | tuple[float, float, float, float] = theme.RADIUS_BUTTON,
                 opacity: float = GLASS_OPACITY, accented: bool = False,
                 border: bool = True):
        super().__init__(text, parent)
        self._radius, self._opacity, self._accented, self._border = radius, opacity, accented, border
        self._hover_progress = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(130)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_step)
        self.setProperty("glass", True)
        self.setProperty("primary", accented)

    def _on_hover_step(self, value: object) -> None:
        self._hover_progress = float(value)
        self.update()

    def _animate_hover(self, target: float) -> None:
        if reduced_motion(self):
            self._hover_anim.stop()
            self._hover_progress = target
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._animate_hover(1.0)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._animate_hover(0.0)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        focused = self.isEnabled() and self.hasFocus() and bool(self.property("keyboardFocus"))
        hp = 1.0 if focused else self._hover_progress
        if self._accented or self.isChecked():
            paint_accent_surface(
                self,
                painter,
                QRectF(self.rect()),
                radius=self._radius,
                hover_progress=hp,
                pressed=self.isDown(),
                enabled=self.isEnabled(),
                border=self._border,
            )
        else:
            paint_glass_control(
                self, painter, self._radius, self._opacity,
                pressed=self.isDown(), border=self._border, hover_progress=hp,
            )
        painter.end()
        super().paintEvent(event)


def paint_switch(painter: QPainter, bounds: QRectF, checked: bool, accent: QColor, *,
                 enabled: bool = True, focused: bool = False) -> None:
    """A borderless pill switch shared by painted Qt controls."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    track = QColor(accent) if checked else QColor(theme.SWITCH_TRACK)
    if enabled and focused:
        track = track.lighter(150)
    track.setAlpha(theme.SWITCH_ON_ALPHA if enabled and checked
                   else theme.SWITCH_OFF_ALPHA if enabled else theme.SWITCH_DISABLED_ALPHA)
    painter.setBrush(track)
    radius = bounds.height() * theme.PILL_RADIUS_RATIO
    painter.drawRoundedRect(bounds, radius, radius)
    if theme.BORDER_WIDTH > 0.0:
        inset = theme.BORDER_WIDTH * 0.5
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(theme.glass_border_color(), theme.BORDER_WIDTH))
        painter.drawRoundedRect(bounds.adjusted(inset, inset, -inset, -inset),
                                max(0.0, radius - inset), max(0.0, radius - inset))
        painter.setPen(Qt.PenStyle.NoPen)
    thumb = QColor(accent) if checked else QColor(MUTED)
    if not enabled:
        thumb.setAlpha(theme.SWITCH_DISABLED_THUMB_ALPHA)
    painter.setBrush(thumb)
    diameter = bounds.height() - 6
    left = bounds.right() - diameter - 3 if checked else bounds.left() + 3
    painter.drawEllipse(QRectF(left, bounds.top() + 3, diameter, diameter))
    painter.restore()


class GlassLineEdit(QLineEdit):
    def __init__(self, parent: QWidget | None = None, *, search_icon: bool = False,
                 opacity: float = GLASS_OPACITY):
        super().__init__(parent)
        self._search_icon = search_icon
        self._opacity = opacity
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        if search_icon:
            self.setTextMargins(26, 0, 0, 0)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        paint_glass_control(self, painter, theme.RADIUS_FIELD, self._opacity)
        if self._search_icon:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(MUTED), theme.STROKE_ICON, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            cy = self.height() / 2
            cx = 20.0
            painter.drawEllipse(QRectF(cx - 5.5, cy - 5.5, 9.5, 9.5))
            painter.drawLine(QPoint(round(cx + 2.5), round(cy + 2.5)), QPoint(round(cx + 6.5), round(cy + 6.5)))
        painter.end()
        super().paintEvent(event)


_DROPDOWN_SHADOW_PAD_X = 12
_DROPDOWN_SHADOW_PAD_TOP = 8
_DROPDOWN_SHADOW_PAD_BOTTOM = 16


class AnchoredGlassPopup(QWidget):
    """Title-bar popup that composites its fade inside a stationary window."""

    closed = pyqtSignal()

    def __init__(self, anchor: QWidget | None, *, card_width: int):
        super().__init__(
            anchor.window() if anchor is not None else None,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self._anchor = anchor
        self._closing = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAutoFillBackground(False)
        self.setFixedWidth(card_width + 2 * _DROPDOWN_SHADOW_PAD_X)

        self._content_layout = QVBoxLayout(self)
        self._content_layout.setContentsMargins(
            _DROPDOWN_SHADOW_PAD_X + 1, _DROPDOWN_SHADOW_PAD_TOP + 1,
            _DROPDOWN_SHADOW_PAD_X + 1, _DROPDOWN_SHADOW_PAD_BOTTOM + 1,
        )
        self._content_layout.setSpacing(0)

        self._fade = QGraphicsOpacityEffect(self)
        self._fade.setOpacity(1.0)
        self._fade.setEnabled(False)
        self.setGraphicsEffect(self._fade)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._fade.setOpacity)
        self._anim.finished.connect(self._finish_animation)

    def is_open(self) -> bool:
        return self.isVisible() and not self._closing

    def _place(self, anchor: QWidget) -> None:
        self.adjustSize()
        point = anchor.mapToGlobal(QPoint(anchor.width(), anchor.height()))
        x = point.x() - self.width() + _DROPDOWN_SHADOW_PAD_X
        y = point.y() + 14 - _DROPDOWN_SHADOW_PAD_TOP
        screen = QApplication.screenAt(point) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 8, min(x, avail.right() - self.width() - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - self.height() - 8))
        self.move(x, y)

    def open_for(self, anchor: QWidget) -> None:
        self._anchor = anchor
        self._closing = False
        fresh = not self.isVisible()
        if fresh:
            self._place(anchor)
        animate = not reduced_motion(self)
        if animate:
            self._anim.setDirection(QAbstractAnimation.Direction.Forward)
            if fresh:
                self._fade.setOpacity(0.0)
            self._fade.setEnabled(True)
        else:
            self._anim.stop()
            self._finish_animation()
        self.show()
        self.raise_()
        if animate:
            self._anim.start()

    def close_animated(self, *, animate: bool = True) -> None:
        if not self.isVisible():
            return
        if not animate or reduced_motion(self):
            self.hide()
        elif not self._closing:
            self._closing = True
            self._fade.setEnabled(True)
            # Reversing the running animation preserves the current opacity.
            self._anim.setDirection(QAbstractAnimation.Direction.Backward)
            self._anim.start()
            if self._anchor is not None:
                self._anchor.update()

    def _finish_animation(self) -> None:
        if self._closing:
            self.hide()
        else:
            self._fade.setOpacity(1.0)
            self._fade.setEnabled(False)

    def sync_appearance(self) -> None:
        if reduced_motion(self) and self._anim.state() == QAbstractAnimation.State.Running:
            self._anim.stop()
            self._finish_animation()
        self.update()

    def mousePressEvent(self, event) -> None:
        if self.rect().contains(event.position().toPoint()):
            super().mousePressEvent(event)
            return
        anchor = self._anchor
        on_anchor = anchor is not None and anchor.rect().contains(
            anchor.mapFromGlobal(event.globalPosition().toPoint())
        )
        if on_anchor:
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        if (on_anchor and self._closing and isinstance(anchor, QAbstractButton)
                and event.button() == Qt.MouseButton.LeftButton):
            anchor.click()
        else:
            self.close_animated()
        event.accept()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close_animated()
            event.accept()
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        self._anim.stop()
        self._closing = False
        self._fade.setEnabled(False)
        super().hideEvent(event)
        self.closed.emit()

    def paintEvent(self, event) -> None:
        card = QRectF(self.rect()).adjusted(_DROPDOWN_SHADOW_PAD_X, _DROPDOWN_SHADOW_PAD_TOP,
                                          -_DROPDOWN_SHADOW_PAD_X, -_DROPDOWN_SHADOW_PAD_BOTTOM)
        if card.isEmpty():
            return
        with QPainter(self) as painter:
            draw_edge_glow(painter, card, radius=float(theme.scaled_radius(theme.RADIUS_CARD)),
                           spread=11.0, y_offset=3.0, max_alpha=68)
            paint_glass(self, painter, radius=theme.RADIUS_CARD, bounds=card)


class GlassMenu(QMenu):
    """Frameless glass context/action menu with outer shadow and fold-open reveal."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAutoFillBackground(False)
        self.setContentsMargins(
            _DROPDOWN_SHADOW_PAD_X,
            _DROPDOWN_SHADOW_PAD_TOP,
            _DROPDOWN_SHADOW_PAD_X,
            _DROPDOWN_SHADOW_PAD_BOTTOM,
        )
        self._open_progress = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(190)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self._anim.finished.connect(self._on_anim_finished)

    def _card_rect(self) -> QRectF:
        return QRectF(
            float(_DROPDOWN_SHADOW_PAD_X),
            float(_DROPDOWN_SHADOW_PAD_TOP),
            max(0.0, float(self.width() - _DROPDOWN_SHADOW_PAD_X * 2)),
            max(0.0, float(self.height() - _DROPDOWN_SHADOW_PAD_TOP - _DROPDOWN_SHADOW_PAD_BOTTOM)),
        )

    def _on_anim_step(self, value: object) -> None:
        self._open_progress = float(value)
        self.setWindowOpacity(max(0.0, min(1.0, self._open_progress * 2.0)))
        unfold_h = max(1, round(self.height() * self._open_progress))
        if self._open_progress < 0.995:
            self.setMask(QRegion(0, 0, max(1, self.width()), unfold_h))
        else:
            self.clearMask()
        self.update()

    def _on_anim_finished(self) -> None:
        self._open_progress = 1.0
        self.clearMask()
        self.setWindowOpacity(1.0)
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._open_progress = 0.0
        self.setWindowOpacity(0.0)
        self.setMask(QRegion(0, 0, max(1, self.width()), 1))
        self._anim.stop()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def hideEvent(self, event) -> None:
        self._anim.stop()
        self._open_progress = 1.0
        self.clearMask()
        self.setWindowOpacity(1.0)
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        card_rect = self._card_rect()
        draw_edge_glow(
            painter,
            card_rect,
            radius=float(theme.RADIUS_BUTTON),
            spread=11.0,
            y_offset=2.0,
            max_alpha=36,
            steps=7,
        )
        paint_glass(self, painter, radius=theme.RADIUS_BUTTON, bounds=card_rect)
        painter.end()
        super().paintEvent(event)


class ElidedLabel(QLabel):
    """A real text label that cannot expand a layout with a long profile name."""

    def __init__(self, text: str | QWidget = "", parent: QWidget | None = None):
        if isinstance(text, QWidget) and parent is None:
            parent = text
            text = ""
        super().__init__(parent)
        self._full_text = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._elide()

    def _elide(self) -> None:
        super().setText(self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width()),
        ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class _DropdownItemDelegate(QStyledItemDelegate):
    def __init__(self, selector: "LauncherComboBox", parent: QWidget):
        super().__init__(parent)
        self.selector = selector

    def sizeHint(self, option, index) -> QSize:
        return QSize(0, max(34, self.selector.height() - 2))

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        popup = self.selector._popup
        if popup is not None and popup._open_progress < 0.995 and not popup._closing:
            row_h = max(1, option.rect.height())
            if popup._open_below:
                vis_idx = max(0, option.rect.y() // row_h)
            else:
                vp_h = self.parent().viewport().height() if isinstance(self.parent(), QListView) else 0
                vis_idx = max(0, (vp_h - option.rect.bottom()) // row_h)
            start = min(0.55, vis_idx * 0.075)
            raw_t = min(1.0, max(0.0, (popup._open_progress - start) / 0.45))
            eased_t = 1.0 - (1.0 - raw_t) ** 3
            painter.setOpacity(eased_t)
            painter.translate(0.0, (1.0 - eased_t) * (-8.0 if popup._open_below else 8.0))
        bounds = QRectF(option.rect).adjusted(0, 1, 0, -1)
        palette = self.selector.window().palette()
        accent = palette.color(QPalette.ColorRole.Highlight)
        on_accent = palette.color(QPalette.ColorRole.HighlightedText)
        selected = index.row() == self.selector.currentIndex()
        view = self.parent()
        hover_alpha = view._hover_fade.alpha(index.row()) if isinstance(view, _DropdownListView) else 0.0
        highlighted = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        if enabled and selected:
            paint_accent_card(
                self.selector,
                painter,
                bounds,
                radius=theme.RADIUS_FIELD,
                accent=accent.lighter(108) if (hover_alpha > 0.5 or highlighted) else accent,
                border=False,
                depth=False,
            )
        elif enabled and hover_alpha > 0.005:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, round(24 * hover_alpha)))
            painter.drawRoundedRect(
                bounds,
                theme.scaled_radius(theme.RADIUS_FIELD),
                theme.scaled_radius(theme.RADIUS_FIELD),
            )
        painter.setFont(self.selector.font())
        painter.setPen(on_accent if (selected and enabled) else QColor(TEXT if enabled else MUTED))
        text_bounds = option.rect.adjusted(10, 0, -30, 0)
        text_bounds = self.selector._paint_item_icon(painter, index.row(), text_bounds)
        label = painter.fontMetrics().elidedText(str(index.data() or ""),
                                                Qt.TextElideMode.ElideRight, max(0, text_bounds.width()))
        painter.drawText(text_bounds, Qt.AlignmentFlag.AlignVCenter, label)
        if selected:
            painter.setPen(QPen(on_accent if enabled else QColor(MUTED), theme.STROKE_ICON, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            x, y = bounds.right() - 16, bounds.center().y()
            check = QPainterPath()
            check.moveTo(x - 4, y)
            check.lineTo(x - 1, y + 3)
            check.lineTo(x + 5, y - 3)
            painter.drawPath(check)
        painter.restore()


class _DropdownListView(QListView):
    def __init__(self, selector: "LauncherComboBox", parent: QWidget):
        super().__init__(parent)
        self.selector = selector
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.viewport().setAutoFillBackground(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(_DropdownItemDelegate(selector, self))
        self.setStyleSheet(theme.DROPDOWN_STYLESHEET)
        enable_smooth_scroll(self)
        self.clicked.connect(selector._choose_index)
        self.activated.connect(selector._choose_index)
        self._hover_fade = HoverFadeTracker(self.viewport())

    def mouseMoveEvent(self, event) -> None:
        idx = self.indexAt(event.position().toPoint())
        row = idx.row() if (idx.isValid() and (idx.flags() & Qt.ItemFlag.ItemIsEnabled)) else None
        self._hover_fade.set_hovered(row)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_fade.set_hovered(None)
        super().leaveEvent(event)

    def currentChanged(self, current, previous) -> None:
        super().currentChanged(current, previous)
        if current.isValid() and not self.underMouse():
            row = current.row() if (current.flags() & Qt.ItemFlag.ItemIsEnabled) else None
            self._hover_fade.set_hovered(row)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_F4):
            self.selector.hidePopup()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.selector._choose_index(self.currentIndex())
        elif event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self.selector.hidePopup()
            self.selector.focusNextPrevChild(event.key() == Qt.Key.Key_Tab)
        else:
            super().keyPressEvent(event)


class _DropdownPopup(QWidget):
    """Own the entire rounded surface, soft drop shadow, and open/close motion."""

    def __init__(self, selector: "LauncherComboBox"):
        super().__init__(selector, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.selector = selector
        background = find_artwork_background(selector)
        images = background._images if background is not None else None
        self._live_backdrop = None
        if background is not None and images is not None:
            from wisc.ui.live_glass import LiveReviewBackdrop

            owner = selector.window()
            source = background if owner is background.window() else owner
            self._live_backdrop = LiveReviewBackdrop(self, source, images.runner)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAutoFillBackground(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            _DROPDOWN_SHADOW_PAD_X + 6,
            _DROPDOWN_SHADOW_PAD_TOP + 6,
            _DROPDOWN_SHADOW_PAD_X + 6,
            _DROPDOWN_SHADOW_PAD_BOTTOM + 6,
        )
        layout.setSpacing(0)
        self.list = _DropdownListView(selector, self)
        layout.addWidget(self.list)

        self._target_pos = QPoint(0, 0)
        self._open_below = True
        self._open_progress = 1.0
        self._closing = False
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self._anim.finished.connect(self._on_anim_finished)

    def _card_rect(self) -> QRectF:
        return QRectF(
            float(_DROPDOWN_SHADOW_PAD_X),
            float(_DROPDOWN_SHADOW_PAD_TOP),
            max(0.0, float(self.width() - _DROPDOWN_SHADOW_PAD_X * 2)),
            max(0.0, float(self.height() - _DROPDOWN_SHADOW_PAD_TOP - _DROPDOWN_SHADOW_PAD_BOTTOM)),
        )

    def _apply_unfold_mask(self, progress: float) -> None:
        if progress >= 0.995:
            self.clearMask()
            return
        unfold_h = max(1, round(self.height() * progress))
        y = 0 if self._open_below else max(0, self.height() - unfold_h)
        self.setMask(QRegion(0, y, max(1, self.width()), unfold_h))

    def _on_anim_step(self, value: object) -> None:
        progress = float(value)
        self._open_progress = progress
        if self._closing:
            offset = round((1.0 - progress) * (-6.0 if self._open_below else 6.0))
            self.move(self._target_pos.x(), self._target_pos.y() + offset)
            self.setWindowOpacity(max(0.0, min(1.0, progress)))
        else:
            self.move(self._target_pos)
            self.setWindowOpacity(max(0.0, min(1.0, progress * 2.2)))
            self._apply_unfold_mask(progress)
            self.update()
            self.list.viewport().update()

    def _on_anim_finished(self) -> None:
        if self._closing:
            self._closing = False
            self._open_progress = 1.0
            self.clearMask()
            self.hide()
            self.setWindowOpacity(1.0)
        else:
            self._open_progress = 1.0
            self.clearMask()
            self.setWindowOpacity(1.0)
            self.update()
            self.list.viewport().update()

    def open_animated(self, card_x: int, card_y: int, card_w: int, card_h: int, *, open_below: bool) -> None:
        self._closing = False
        self._anim.stop()
        self._open_below = open_below
        self._open_progress = 0.0
        self._target_pos = QPoint(card_x - _DROPDOWN_SHADOW_PAD_X, card_y - _DROPDOWN_SHADOW_PAD_TOP)
        popup_w = card_w + _DROPDOWN_SHADOW_PAD_X * 2
        popup_h = card_h + _DROPDOWN_SHADOW_PAD_TOP + _DROPDOWN_SHADOW_PAD_BOTTOM
        self.resize(popup_w, popup_h)
        self.move(self._target_pos)
        if reduced_motion(self.selector):
            self._on_anim_finished()
            self.show()
            return
        self.setWindowOpacity(0.0)
        self._apply_unfold_mask(0.0)
        self.show()
        self.update()
        self._anim.setDuration(230)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def close_animated(self, *, animate: bool = True) -> None:
        if not self.isVisible():
            self._closing = False
            self._open_progress = 1.0
            self.clearMask()
            self._anim.stop()
            return
        if not animate:
            self._closing = False
            self._open_progress = 1.0
            self.clearMask()
            self._anim.stop()
            self.hide()
            self.setWindowOpacity(1.0)
            return
        if self._closing:
            return
        self._closing = True
        self._open_progress = 1.0
        self.clearMask()
        current = self.windowOpacity()
        self._anim.stop()
        self._anim.setDuration(110)
        self._anim.setStartValue(current)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        card_rect = self._card_rect()
        draw_edge_glow(
            painter,
            card_rect,
            radius=float(theme.RADIUS_BUTTON),
            spread=11.0,
            y_offset=2.0,
            max_alpha=36,
            steps=7,
        )
        # Popups need their own complete glass surface. Inset field painting
        # assumes an opaque parent and leaves underlying controls sharp here.
        paint_glass(
            self, painter, radius=theme.RADIUS_FIELD, opacity=self.selector._opacity,
            bounds=card_rect,
            layer=self._live_backdrop.sample if self._live_backdrop is not None else None,
        )

    def hideEvent(self, event) -> None:
        self._closing = False
        self._open_progress = 1.0
        self.clearMask()
        self._anim.stop()
        super().hideEvent(event)
        # Outside clicks also close Qt.Popup windows; reset the combo's state.
        if self.selector._popup_owner is not None:
            self.selector._popup_owner.removeEventFilter(self.selector)
            self.selector._popup_owner = None
        QComboBox.hidePopup(self.selector)
        self.selector.update()


class LauncherComboBox(QComboBox):
    """Shared glass selector with content sizing and a field-width popup."""

    ICON_SOURCE_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent: QWidget | None = None, *, height: int = 48,
                 min_width: int = 100, max_width: int = 280, prefix: str = "",
                 opacity: float = GLASS_OPACITY, images: "ContentImages | None" = None):
        super().__init__(parent)
        self._prefix = prefix
        self._opacity = opacity
        self._images = images
        self._popup: _DropdownPopup | None = None
        self._popup_owner: QWidget | None = None
        if images is not None:
            images.ready.connect(self._on_item_icon_ready)
        self.setFixedHeight(height)
        self.setMinimumWidth(min_width)
        self.setMaximumWidth(max_width)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMaxVisibleItems(8)

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        label_width = max((metrics.horizontalAdvance(self.itemText(i))
                           for i in range(self.count())), default=metrics.horizontalAdvance(self.placeholderText()))
        prefix_width = metrics.horizontalAdvance(self._prefix) + 8 if self._prefix else 0
        icon_width = self.iconSize().width() + theme.TOOLBAR_GAP if self._images is not None else 0
        width = min(self.maximumWidth(), max(self.minimumWidth(), label_width + prefix_width + icon_width + 44))
        return QSize(width, self.minimumHeight())

    def minimumSizeHint(self) -> QSize:
        return QSize(self.minimumWidth(), self.minimumHeight())

    def _icon_limit(self) -> int:
        size = self.iconSize()
        return ceil(max(size.width(), size.height()) * self.devicePixelRatioF())

    def _on_item_icon_ready(self, key: str) -> None:
        if self.isVisible() and key.startswith(f"{self._icon_limit()}:"):
            self.update()
            if self._popup is not None and self._popup.isVisible():
                self._popup.list.viewport().update()

    def _paint_item_icon(self, painter: QPainter, row: int, text_bounds: QRect) -> QRect:
        if self._images is None or not (source := self.itemData(row, self.ICON_SOURCE_ROLE)):
            return text_bounds
        size = self.iconSize()
        limit = self._icon_limit()
        image = self._images.get(source, limit) or self._images.fallback
        target = QRect(QPoint(), image.size().scaled(size, Qt.AspectRatioMode.KeepAspectRatio))
        target.moveCenter(QPoint(text_bounds.left() + size.width() // 2, text_bounds.center().y()))
        painter.save()
        # Preserve the edges of small pixel-art icons when enlarging them.
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, max(image.width(), image.height()) >= limit)
        painter.drawPixmap(target, image)
        painter.restore()
        return text_bounds.adjusted(size.width() + theme.TOOLBAR_GAP, 0, 0, 0)

    def view(self) -> QListView:
        if self._popup is None:
            self._popup = _DropdownPopup(self)
        return self._popup.list

    def showPopup(self) -> None:
        if not self.isEnabled() or not self.count() or not self.isVisible():
            return
        view = self.view()
        if self._popup.isVisible():
            self.hidePopup()
            return
        view.setModel(self.model())
        view.setModelColumn(self.modelColumn())
        view.setRootIndex(self.rootModelIndex())
        view.setFont(self.font())
        owner = self.window()
        self._popup.setPalette(owner.palette())
        available = owner.rect().translated(owner.mapToGlobal(QPoint(0, 0)))
        screen = self.screen()
        if screen is not None:
            available = available.intersected(screen.availableGeometry())
        available.adjust(4, 4, -4, -4)
        top = self.mapToGlobal(QPoint(0, 0))
        bottom = self.mapToGlobal(QPoint(0, self.height()))
        below, above = available.bottom() - bottom.y() - 4, top.y() - available.top() - 4
        row_height = max(34, self.height() - 2)
        desired_height = min(self.count(), self.maxVisibleItems()) * row_height + 12
        open_below = desired_height <= below or below >= above
        height = min(desired_height, max(1, below if open_below else above))
        width = min(self.width(), available.width())
        x = max(available.left(), min(top.x(), available.right() - width + 1))
        y = max(available.top(), bottom.y() + 4 if open_below else top.y() - height - 4)
        self._popup_owner = owner
        owner.installEventFilter(self)
        self._popup.open_animated(x, y, width, height, open_below=open_below)
        index = self.model().index(self.currentIndex(), self.modelColumn(), self.rootModelIndex())
        view.setCurrentIndex(index)
        view.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        view.setFocus(Qt.FocusReason.PopupFocusReason)
        self.update()

    def hidePopup(self, *, animate: bool = True) -> None:
        animate = animate and not reduced_motion(self)
        if self._popup is not None:
            self._popup.close_animated(animate=animate)
        if not animate:
            if self._popup_owner is not None:
                self._popup_owner.removeEventFilter(self)
                self._popup_owner = None
            super().hidePopup()
        self.update()

    def _choose_index(self, index) -> None:
        if not index.isValid() or not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            return
        row = index.row()
        self.hidePopup()
        self.setCurrentIndex(row)
        self.activated.emit(row)
        self.textActivated.emit(self.itemText(row))

    def eventFilter(self, watched, event) -> bool:
        if watched is self._popup_owner and event.type() in (
            QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Hide,
        ):
            self.hidePopup(animate=False)
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:
        self.hidePopup(animate=False)
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        self.hidePopup(animate=False)
        super().resizeEvent(event)

    def wheelEvent(self, event) -> None:
        # Scrolling a page must not accidentally change its filters or theme.
        event.ignore()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4) or (
            event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and event.modifiers() & Qt.KeyboardModifier.AltModifier
        ):
            self.showPopup()
        else:
            super().keyPressEvent(event)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        is_open = self._popup is not None and self._popup.isVisible()
        paint_glass_control(self, painter, theme.RADIUS_FIELD, self._opacity, pressed=is_open)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self.font())
        left = 12
        if self._prefix:
            painter.setPen(QColor(MUTED))
            prefix_width = painter.fontMetrics().horizontalAdvance(self._prefix)
            painter.drawText(self.rect().adjusted(left, 0, -32, 0), Qt.AlignmentFlag.AlignVCenter, self._prefix)
            left += prefix_width + 8
        painter.setPen(QColor(TEXT if self.isEnabled() else MUTED))
        label_bounds = self.rect().adjusted(left, 0, -32, 0)
        label_bounds = self._paint_item_icon(painter, self.currentIndex(), label_bounds)
        label = painter.fontMetrics().elidedText(self.currentText() or self.placeholderText(),
                                                Qt.TextElideMode.ElideRight, max(0, label_bounds.width()))
        painter.drawText(label_bounds, Qt.AlignmentFlag.AlignVCenter, label)
        accent = self.window().palette().color(QPalette.ColorRole.Highlight)
        painter.setPen(QPen(accent if is_open else QColor(MUTED), theme.STROKE_CHEVRON, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        x, y = self.width() - 17, self.height() / 2
        direction = -1 if is_open else 1
        arrow = QPainterPath()
        arrow.moveTo(x - 4, y - direction * 2)
        arrow.lineTo(x, y + direction * 2)
        arrow.lineTo(x + 4, y - direction * 2)
        painter.drawPath(arrow)


@lru_cache(maxsize=24)
def _cached_blur_pixmap(cache_key: int, width: int, height: int, radius: float, pixmap_ref: QPixmap) -> QPixmap:
    """Blur a QPixmap once using QGraphicsBlurEffect and cache by cacheKey."""
    if pixmap_ref.isNull():
        return pixmap_ref
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(pixmap_ref)
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(radius)
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.PerformanceHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    out = QPixmap(pixmap_ref.size())
    out.setDevicePixelRatio(pixmap_ref.devicePixelRatioF())
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    scene.render(painter, QRectF(0, 0, width, height), QRectF(0, 0, width, height))
    painter.end()
    return out


def blur_pixmap(pixmap: QPixmap, radius: float = 18.0) -> QPixmap:
    """Return a cached blurred copy of a QPixmap."""
    if pixmap.isNull():
        return pixmap
    return _cached_blur_pixmap(pixmap.cacheKey(), pixmap.width(), pixmap.height(), radius, pixmap)


def _profile_soft_source(artwork_path: str) -> tuple[str, bool]:
    source = Path(artwork_path)
    bundled = source.parent / "blurred" / source.name
    return (str(bundled), False) if bundled.is_file() else (artwork_path, True)


def profile_surface_image_keys(images: "ContentImages", artwork_path: str, icon_path: str) -> frozenset[str]:
    frosted_path, needs_blur = _profile_soft_source(artwork_path)
    return frozenset((
        images.key(artwork_path, 480),
        images.key(frosted_path, 480, blur=needs_blur),
        images.key(icon_path, 32),
    ))


def compose_profile_surface(artwork_path: str, icon_path: str, w: int, h: int, scale: float,
                            images: "ContentImages | None" = None) -> QPixmap:
    """Artwork/caption surface shared by shelf widgets and virtual library cards."""
    bounds = QRectF(0, 0, w, h).adjusted(1, 1, -1, -1)
    surface = QPixmap(ceil(w * scale), ceil(h * scale))
    surface.setDevicePixelRatio(scale)
    surface.fill(Qt.GlobalColor.transparent)
    p = QPainter(surface)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    card_radius = theme.scaled_radius(theme.RADIUS_CARD)
    clip.addRoundedRect(bounds, card_radius, card_radius)
    p.setClipPath(clip)
    p.fillRect(bounds, QColor(SURFACE))
    if images is None:
        artwork = card_artwork_thumbnail(artwork_path)
        frosted = card_frosted_thumbnail(artwork_path)
        icon = artwork_image(icon_path)
    else:
        frosted_path, needs_blur = _profile_soft_source(artwork_path)
        artwork = images.get(artwork_path, 480)
        frosted = images.get(frosted_path, 480, blur=needs_blur)
        icon = images.get(icon_path, 32)
    if images is None and frosted is None and artwork is not None:
        frosted = blur_pixmap(artwork, 18.0)
    if artwork is not None:
        draw_cover(p, artwork, bounds)
    caption = QRectF(bounds.left(), h - 60, bounds.width(), 59)
    p.save()
    p.setClipRect(caption, Qt.ClipOperation.IntersectClip)
    if frosted is not None or artwork is not None:
        draw_cover(p, frosted if frosted is not None else artwork, bounds)
    p.fillRect(caption, theme.with_alpha(SURFACE, theme.CARD_CAPTION_ALPHA))
    p.restore()
    shade = QLinearGradient(0, h * 0.32, 0, h)
    shade.setColorAt(0, theme.with_alpha(SURFACE, theme.CARD_SHADE_TOP_ALPHA))
    shade.setColorAt(1, theme.with_alpha(SURFACE, theme.CARD_SHADE_BOTTOM_ALPHA))
    p.fillRect(bounds, shade)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    if icon is not None:
        icon_size = 36
        icon_x = 14.0
        icon_y = h - 30 - icon_size / 2
        icon_rect = QRectF(icon_x, icon_y, icon_size, icon_size)
        shadow_center = QPointF(icon_rect.center().x(), icon_rect.center().y() + 2.0)
        shadow_radius = icon_size * 0.85
        shadow_grad = QRadialGradient(shadow_center, shadow_radius)
        shadow_grad.setColorAt(0.0, QColor(0, 0, 0, 210))
        shadow_grad.setColorAt(0.58, QColor(0, 0, 0, 135))
        shadow_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow_grad)
        p.drawEllipse(shadow_center, shadow_radius, shadow_radius)
        icon_clip = QPainterPath()
        icon_radius = float(theme.scaled_radius(theme.RADIUS_FIELD))
        icon_clip.addRoundedRect(icon_rect, icon_radius, icon_radius)
        p.save()
        p.setClipPath(icon_clip)
        p.drawPixmap(icon_rect, icon, QRectF(icon.rect()))
        p.restore()
    p.end()
    return surface


def paint_profile_caption(painter: QPainter, title: str, details: str, w: int, h: int,
                          accent: str, *, selected: bool = False,
                          highlighted: bool = False, highlight_progress: float | None = None,
                          on_accent: str = SURFACE) -> None:
    """Keep artwork cards identical in native widgets and model/view rendering."""
    bounds = QRectF(0, 0, w, h).adjusted(1, 1, -1, -1)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    card_radius = theme.scaled_radius(theme.RADIUS_CARD)
    hp = (1.0 if highlighted else 0.0) if highlight_progress is None else max(0.0, min(1.0, highlight_progress))
    if hp > 0.005:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.with_alpha(TEXT, round(theme.WINDOW_HOVER_ALPHA * hp)))
        painter.drawRoundedRect(bounds, card_radius, card_radius)
    left = 62
    text_width = max(0, w - left - 14 - (30 if selected else 0))
    painter.setPen(QColor(TEXT))
    painter.setFont(ui_font(theme.FONT_SUBHEADING, bold=True))
    title = painter.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, text_width)
    painter.drawText(left, h - 33, title)
    painter.setPen(QColor(MUTED))
    painter.setFont(ui_font(theme.FONT_DETAIL))
    details = painter.fontMetrics().elidedText(details, Qt.TextElideMode.ElideRight, text_width)
    painter.drawText(left, h - 14, details)
    if selected:
        painter.save()
        painter.translate(w - 24, h - 30)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(accent))
        painter.drawEllipse(QRectF(-10, -10, 20, 20))
        painter.setPen(QPen(QColor(on_accent), theme.STROKE_SELECTION, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        check = QPainterPath()
        check.moveTo(-4, 0)
        check.lineTo(-1, 3)
        check.lineTo(4, -3)
        painter.drawPath(check)
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(accent), theme.STROKE_SELECTION))
        painter.drawRoundedRect(bounds, card_radius, card_radius)
    elif hp > 0.005:
        paint_glass_border(painter, bounds, card_radius)
        paint_glass_border(painter, bounds, card_radius, color=theme.with_alpha(TEXT, round(105 * hp)),
                           width=theme.STROKE_FOCUS)
    else:
        paint_glass_border(painter, bounds, card_radius)


def paint_profile_actions(painter: QPainter, center: QPoint) -> None:
    """Draw the menu dots without triggering an expensive fallback font lookup."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(TEXT))
    for offset in (-5, 0, 5):
        painter.drawEllipse(QRectF(center.x() + offset - 1.5, center.y() - 1.5, 3, 3))


@lru_cache(maxsize=8)
def profile_actions_icon(scale: float) -> QIcon:
    pixmap = QPixmap(ceil(18 * scale), ceil(18 * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_profile_actions(painter, QPoint(9, 9))
    painter.end()
    return QIcon(pixmap)


def resolve_profile_icon_path(icon_value: object) -> Path:
    """Resolve a stored icon name or path to an existing PNG file."""
    if isinstance(icon_value, str) and icon_value.strip():
        candidate = Path(icon_value)
        if candidate.is_file():
            return candidate
        filename = icon_value if icon_value.endswith(".png") else f"{icon_value}.png"
        for folder in ("icon_blocks", "icon_faces"):
            named = ASSETS_DIR / "icons" / folder / filename
            if named.is_file():
                return named
    return ASSETS_DIR / "icons" / "icon_blocks" / "grass_block.png"


@lru_cache(maxsize=16)
def _profile_menu_icon(key: str, color: str = MUTED) -> QIcon:
    """Minimal 14px icons for profile action menus."""
    asset_map = {
        "home": ASSETS_DIR / "tab-icons" / "home.svg",
        "play": ASSETS_DIR / "tab-icons" / "play.svg",
        "mods": ASSETS_DIR / "tab-icons" / "mods.svg",
        "repair": ASSETS_DIR / "settings" / "refresh.svg",
    }
    if key in asset_map and asset_map[key].is_file():
        return asset_icon(asset_map[key], color)

    pixmap = QPixmap(28, 28)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if key == "edit":
        pencil = QPainterPath()
        pencil.moveTo(2.2, 11.8)
        pencil.lineTo(2.9, 9.1)
        pencil.lineTo(9.4, 2.6)
        pencil.lineTo(11.4, 4.6)
        pencil.lineTo(4.9, 11.1)
        pencil.closeSubpath()
        p.drawPath(pencil)
        p.drawLine(QPointF(8.1, 3.9), QPointF(10.1, 5.9))
    elif key == "folder":
        path = QPainterPath()
        path.moveTo(2.0, 4.0)
        path.lineTo(5.5, 4.0)
        path.lineTo(6.8, 5.5)
        path.lineTo(12.0, 5.5)
        path.lineTo(12.0, 11.0)
        path.lineTo(2.0, 11.0)
        path.closeSubpath()
        p.drawPath(path)
    elif key == "duplicate":
        p.drawRoundedRect(QRectF(2.2, 4.8, 6.8, 7.0), 1.4, 1.4)
        back = QPainterPath()
        back.moveTo(4.8, 4.8)
        back.lineTo(4.8, 3.4)
        back.quadTo(4.8, 2.2, 6.0, 2.2)
        back.lineTo(10.6, 2.2)
        back.quadTo(11.8, 2.2, 11.8, 3.4)
        back.lineTo(11.8, 8.0)
        back.quadTo(11.8, 9.2, 10.6, 9.2)
        back.lineTo(9.0, 9.2)
        p.drawPath(back)
    elif key == "move_up":
        p.drawLine(QPointF(7.0, 3.0), QPointF(7.0, 11.0))
        p.drawLine(QPointF(4.0, 6.0), QPointF(7.0, 3.0))
        p.drawLine(QPointF(10.0, 6.0), QPointF(7.0, 3.0))
    elif key == "move_down":
        p.drawLine(QPointF(7.0, 3.0), QPointF(7.0, 11.0))
        p.drawLine(QPointF(4.0, 8.0), QPointF(7.0, 11.0))
        p.drawLine(QPointF(10.0, 8.0), QPointF(7.0, 11.0))
    elif key == "delete":
        p.drawLine(QPointF(2.5, 4.0), QPointF(11.5, 4.0))
        p.drawLine(QPointF(5.5, 2.5), QPointF(8.5, 2.5))
        p.drawRoundedRect(QRectF(3.8, 4.0, 6.4, 7.5), 1.0, 1.0)
        p.drawLine(QPointF(5.8, 6.2), QPointF(5.8, 9.3))
        p.drawLine(QPointF(8.2, 6.2), QPointF(8.2, 9.3))

    p.end()
    return QIcon(pixmap)


def build_profile_actions_menu(
    parent: QWidget,
    *,
    installed: bool,
    include_open_home: bool = True,
    on_action: Callable[[str], None],
) -> GlassMenu:
    """Build the shared profile context/action menu."""
    menu = GlassMenu(parent)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    actions: list[tuple[str, str] | None] = []
    if include_open_home:
        actions.append(("home", "Open on Home"))
    actions.extend([
        ("play", "Play" if installed else "Install && Play"),
        ("edit", "Edit"),
        ("folder", "Open Folder"),
        ("mods", "Mods && Content"),
        ("duplicate", "Duplicate"),
        ("repair", "Repair"),
        None,
        ("move_up", "Move Up"),
        ("move_down", "Move Down"),
        None,
        ("delete", "Delete"),
    ])
    for entry in actions:
        if entry is None:
            menu.addSeparator()
        else:
            key, label = entry
            icon = _profile_menu_icon(key, "#F87171" if key == "delete" else MUTED)
            menu.addAction(icon, label, lambda checked=False, action=key: on_action(action))
    return menu


class ProfileCard(QAbstractButton):
    """An artwork card with native button, keyboard, and selection semantics."""

    def __init__(self, title: str, details: str, artwork: Path, icon: Path,
                 accent: str, parent: QWidget | None = None, *,
                 images: "ContentImages | None" = None):
        super().__init__(parent)
        self.title, self.details = title, details
        self._artwork, self._icon = str(artwork), str(icon)
        self._images = images
        if images is not None:
            self._image_keys = profile_surface_image_keys(images, self._artwork, self._icon)
            images.ready.connect(self._image_ready)
        self._accent = accent
        self._actions_menu: QMenu | None = None
        self._actions_button: QToolButton | None = None
        self._surface: QPixmap | None = None
        self._surface_size: tuple[int, int, float] | None = None
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(150)
        self.setMinimumWidth(160)
        self.setAccessibleName(title)
        self.setAccessibleDescription(details)
        self.setToolTip(f"{title}\n{details}")

    def sizeHint(self) -> QSize:
        return QSize(280, 150)

    def _image_ready(self, key: str) -> None:
        if key in self._image_keys:
            self._surface = None
            self.update()

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        self.update()

    def set_preview(self, title: str, details: str, icon: Path, artwork: Path | None = None) -> None:
        """Update card text, icon, and artwork in place for live profile previews."""
        icon_str = str(icon)
        icon_changed = icon_str != self._icon
        artwork_changed = False
        if artwork is not None:
            artwork_str = str(artwork)
            if artwork_str != self._artwork:
                artwork_changed = True
                self._artwork = artwork_str
        self.title = title
        self.details = details
        self._icon = icon_str
        self.setAccessibleName(title)
        self.setAccessibleDescription(details)
        self.setToolTip(f"{title}\n{details}")
        if icon_changed or artwork_changed:
            if self._images is not None:
                self._image_keys = profile_surface_image_keys(self._images, self._artwork, self._icon)
            self._surface = None
        self.update()

    def hideEvent(self, event) -> None:
        self._surface = None
        super().hideEvent(event)

    def set_actions_menu(self, menu: QMenu) -> None:
        self._actions_menu = menu
        if self._actions_button is None:
            self._actions_button = QToolButton(self)
            self._actions_button.setIcon(profile_actions_icon(self.devicePixelRatioF()))
            self._actions_button.setIconSize(QSize(18, 18))
            self._actions_button.setObjectName("cardActions")
            self._actions_button.setFixedSize(30, 30)
            self._actions_button.setAccessibleName(f"Actions for {self.title}")
            self._actions_button.setToolTip("Profile actions")
            self._actions_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._actions_button.setMenu(menu)
        self._actions_button.move(self.width() - 42, 10)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._surface = None
        if self._actions_button is not None:
            self._actions_button.move(self.width() - 42, 10)

    def contextMenuEvent(self, event) -> None:
        if self._actions_menu is not None:
            self._actions_menu.popup(event.globalPos())
            event.accept()
        else:
            super().contextMenuEvent(event)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()

    def _compose_surface(self, bounds: QRectF | None = None) -> QPixmap:
        return compose_profile_surface(self._artwork, self._icon, max(self.width(), 160),
                                       max(self.height(), 150), self.devicePixelRatioF(), self._images)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not self.isEnabled():
            painter.setOpacity(theme.DISABLED_CARD_OPACITY)
        bounds = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        key = (self.width(), self.height(), self.devicePixelRatioF(), theme.CORNER_SCALE)
        if self._surface is None or self._surface_size != key:
            self._surface = self._compose_surface(bounds)
            self._surface_size = key
        painter.drawPixmap(0, 0, self._surface)
        hp = max(widget_hover_progress(self), 1.0 if (self.hasFocus() and self.property("keyboardFocus")) else 0.0)
        paint_profile_caption(painter, self.title, self.details, self.width(), self.height(), self._accent,
                              selected=self.isChecked(), on_accent=self.palette().highlightedText().color().name(),
                              highlight_progress=hp)


REVEAL_TOTAL_MS = 500
REVEAL_SPREAD_MS = 100.0
REVEAL_NEAR_MS = 320.0
REVEAL_FAR_DELTA_MS = 80.0
REVEAL_RISE_PX = 16.0


def reveal_wave_window(ratio: float) -> tuple[float, float]:
    """Return (start_t, span_t) in [0, 1] for an element at normalized distance ratio."""
    clamped = max(0.0, min(1.0, ratio))
    start_t = (clamped * REVEAL_SPREAD_MS) / REVEAL_TOTAL_MS
    span_t = (REVEAL_NEAR_MS + clamped * REVEAL_FAR_DELTA_MS) / REVEAL_TOTAL_MS
    return start_t, span_t


def reveal_wave_sample(progress: float, start_t: float, span_t: float) -> tuple[float, float]:
    """Return (opacity, dy_px) using OneClient-style OutCubic Soft Rise & Settle."""
    local = max(0.0, min(1.0, (progress - start_t) / max(span_t, 1e-4)))
    eased = 1.0 - (1.0 - local) ** 3
    return eased, (1.0 - eased) * REVEAL_RISE_PX


class _RevealOverlay(QWidget):
    """Lightweight sub-pixel QPainter overlay for 60fps reveal waves."""

    def __init__(self, parent: QWidget, items: list[tuple[QPixmap, QPointF, float, float]], rise_scale: float):
        super().__init__(parent)
        self._items = items
        self._rise_scale = rise_scale
        self._progress = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setGeometry(parent.rect())
        self.raise_()
        self.show()

    def set_progress(self, progress: float) -> None:
        self._progress = progress
        self.update()

    def set_items(self, items: list[tuple[QPixmap, QPointF, float, float]]) -> None:
        self._items = items
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for pixmap, origin, start_t, span_t in self._items:
            opacity, dy = reveal_wave_sample(self._progress, start_t, span_t)
            if opacity <= 0.0:
                continue
            painter.setOpacity(opacity)
            painter.drawPixmap(QPointF(origin.x(), origin.y() + dy * self._rise_scale), pixmap)


class StaggeredReveal(QObject):
    """Interruptible, misplace-resistant OutCubic sub-pixel Soft Rise & Settle wave."""

    def __init__(self, parent: QObject | None = None, *, duration_ms: int = REVEAL_TOTAL_MS,
                 offset_y: float = REVEAL_RISE_PX, max_items: int = 24):
        super().__init__(parent)
        self._duration_ms = duration_ms
        self._offset_y = float(offset_y)
        self._max_items = max_items
        self._widgets: list[QWidget] = []
        self._watched: list[QWidget] = []
        self._effects: dict[int, QGraphicsOpacityEffect] = {}
        self._timings: dict[int, tuple[float, float]] = {}
        self._wave_origin = QPoint(0, 0)
        self._explicit_targets: list[QWidget] | None = None
        self._min_dist = 0.0
        self._span = 1.0
        self._refresh_pending = False
        self._refreshing = False
        self._overlay: _RevealOverlay | None = None
        self._container: QWidget | None = None
        self._generation = 0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(self._duration_ms)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._on_step)
        self._anim.finished.connect(self._on_finished)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._container:
            if event.type() == QEvent.Type.Hide:
                self.stop()
            elif event.type() == QEvent.Type.Resize and event.size() != event.oldSize():
                self.stop()
        if (
            event.type() == QEvent.Type.LayoutRequest
            and watched in self._watched
            and not self._refreshing
            and self._overlay is not None
            and self._anim.state() == QAbstractAnimation.State.Running
        ):
            self._schedule_refresh()
        return super().eventFilter(watched, event)

    def stop(self) -> None:
        self._generation += 1
        self._refresh_pending = False
        if self._anim.state() != QAbstractAnimation.State.Stopped:
            self._anim.stop()
        for watched in self._watched:
            try:
                watched.removeEventFilter(self)
            except RuntimeError:
                pass
        self._watched.clear()
        self._container = None
        if self._overlay is not None:
            try:
                self._overlay.hide()
                self._overlay.deleteLater()
            except RuntimeError:
                pass
            self._overlay = None
        for widget in self._widgets:
            try:
                widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
        self._widgets.clear()
        self._effects.clear()
        self._timings.clear()
        self._explicit_targets = None

    def reveal(self, container: QWidget, *, origin: QPoint | None = None,
               targets: list[QWidget] | None = None) -> None:
        self.stop()
        if reduced_motion(container):
            return
        gen = self._generation
        QTimer.singleShot(0, lambda: self._start_wave(container, origin, targets, gen, 0))

    def _collect_targets(self, container: QWidget) -> list[QWidget]:
        candidates: list[QWidget] = []
        seen: set[int] = set()
        for child in container.findChildren(QWidget):
            if not child.isVisible() or child.width() < 20 or child.height() < 20:
                continue
            if isinstance(child, QListView):
                continue
            is_block = isinstance(child, (GlassPanel, ProfileCard)) or child.objectName() in ("homeHero", "launchBar")
            is_control = isinstance(child, (QAbstractButton, QLineEdit, QComboBox))
            if is_block or is_control:
                parent = child.parentWidget()
                skip = False
                while parent is not None and parent is not container:
                    if id(parent) in seen or isinstance(parent, QListView):
                        skip = True
                        break
                    parent = parent.parentWidget()
                if not skip:
                    seen.add(id(child))
                    candidates.append(child)
        return candidates[:self._max_items]

    def _activate_layouts(self, container: QWidget) -> None:
        if container.layout() is not None:
            container.layout().activate()
        for child in container.findChildren(QWidget):
            if child.layout() is not None and child.isVisible():
                child.layout().activate()

    def _snapshot_widget(self, widget: QWidget, container: QWidget) -> tuple[QPixmap, QPointF]:
        dpr = widget.devicePixelRatioF()
        pixmap = QPixmap(max(1, round(widget.width() * dpr)), max(1, round(widget.height() * dpr)))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        effect = self._effects.get(id(widget))
        was_enabled = effect.isEnabled() if effect is not None else False
        was_translucent = widget.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if effect is not None and was_enabled:
            effect.setEnabled(False)
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        try:
            widget.render(
                pixmap,
                QPoint(0, 0),
                QRegion(),
                QWidget.RenderFlag.DrawWindowBackground | QWidget.RenderFlag.DrawChildren,
            )
        finally:
            widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, was_translucent)
            if effect is not None and was_enabled:
                effect.setEnabled(True)
        pos = QPointF(widget.mapTo(container, QPoint(0, 0)))
        return pixmap, pos

    def _start_wave(self, container: QWidget, origin: QPoint | None,
                    targets: list[QWidget] | None, gen: int, attempt: int = 0) -> None:
        if gen != self._generation:
            return
        try:
            if not container.isVisible():
                return
            parent = container.parentWidget()
            if (container.width() <= 8 or container.height() <= 8) and parent is not None and parent.layout() is not None:
                parent.layout().activate()
            if container.width() <= 8 or container.height() <= 8:
                if attempt < 2:
                    QTimer.singleShot(0, lambda: self._start_wave(container, origin, targets, gen, attempt + 1))
                return
        except RuntimeError:
            return

        self._activate_layouts(container)
        wave_origin = origin if origin is not None else QPoint(0, 0)
        self._wave_origin = wave_origin
        self._explicit_targets = list(targets) if targets is not None else None

        for view in container.findChildren(QListView):
            if view.isVisible() and callable(getattr(view, "reveal_wave", None)):
                view_origin = view.viewport().mapFrom(container, wave_origin)
                view.reveal_wave(view_origin)

        widgets = [w for w in (targets if targets is not None else self._collect_targets(container)) if w.isVisible()]
        if not widgets:
            return

        scored: list[tuple[float, QWidget]] = []
        for w in widgets:
            center = w.mapTo(container, QPoint(w.width() // 2, w.height() // 2))
            dist = hypot(center.x() - wave_origin.x(), center.y() - wave_origin.y())
            scored.append((dist, w))
        scored.sort(key=lambda item: item[0])

        min_dist = scored[0][0]
        max_dist = max(scored[-1][0], min_dist + 1.0)
        span = max_dist - min_dist
        self._min_dist = min_dist
        self._span = span

        overlay_items: list[tuple[QPixmap, QPointF, float, float]] = []
        for dist, widget in scored:
            ratio = (dist - min_dist) / span
            start_t, span_t = reveal_wave_window(ratio)
            pixmap, pos = self._snapshot_widget(widget, container)
            effect = QGraphicsOpacityEffect(widget)
            effect.setOpacity(0.0)
            widget.setGraphicsEffect(effect)
            self._effects[id(widget)] = effect
            self._timings[id(widget)] = (start_t, span_t)
            self._widgets.append(widget)
            overlay_items.append((pixmap, pos, start_t, span_t))

        self._container = container
        rise_scale = self._offset_y / max(REVEAL_RISE_PX, 1e-4)
        self._overlay = _RevealOverlay(container, overlay_items, rise_scale)
        self._watched = [container]
        for area in container.findChildren(QScrollArea):
            inner = area.widget()
            if inner is not None and inner not in self._watched:
                self._watched.append(inner)
        for watched in self._watched:
            watched.installEventFilter(self)
        self._anim.setDuration(self._duration_ms)
        self._anim.start()

    def _schedule_refresh(self) -> None:
        if self._refresh_pending:
            return
        self._refresh_pending = True
        gen = self._generation
        QTimer.singleShot(0, lambda: self._refresh_wave(gen))

    def _refresh_wave(self, gen: int) -> None:
        self._refresh_pending = False
        if gen != self._generation or self._overlay is None or self._container is None:
            return
        container = self._container
        self._refreshing = True
        try:
            if not container.isVisible():
                return
            self._activate_layouts(container)
            source = self._explicit_targets if self._explicit_targets is not None else self._collect_targets(container)
            widgets = [w for w in source if w.isVisible()]
            active_ids = {id(w) for w in widgets}
            for old in self._widgets:
                if id(old) not in active_ids:
                    try:
                        old.setGraphicsEffect(None)
                    except RuntimeError:
                        pass
                    self._effects.pop(id(old), None)
                    self._timings.pop(id(old), None)
            overlay_items: list[tuple[QPixmap, QPointF, float, float]] = []
            next_widgets: list[QWidget] = []
            for widget in widgets:
                wid = id(widget)
                timing = self._timings.get(wid)
                if timing is None:
                    center = widget.mapTo(container, QPoint(widget.width() // 2, widget.height() // 2))
                    dist = hypot(center.x() - self._wave_origin.x(), center.y() - self._wave_origin.y())
                    ratio = max(0.0, min(1.0, (dist - self._min_dist) / self._span))
                    timing = reveal_wave_window(ratio)
                    self._timings[wid] = timing
                pixmap, pos = self._snapshot_widget(widget, container)
                if wid not in self._effects:
                    effect = QGraphicsOpacityEffect(widget)
                    effect.setOpacity(0.0)
                    widget.setGraphicsEffect(effect)
                    self._effects[wid] = effect
                next_widgets.append(widget)
                overlay_items.append((pixmap, pos, timing[0], timing[1]))
            self._widgets = next_widgets
            self._overlay.setGeometry(container.rect())
            self._overlay.set_items(overlay_items)
            self._overlay.raise_()
        except RuntimeError:
            self.stop()
        finally:
            self._refreshing = False

    def _on_step(self, value: object) -> None:
        if self._overlay is not None:
            self._overlay.set_progress(float(value))

    def _on_finished(self) -> None:
        self.stop()


def content_tile_icon_rect(rect: QRect, size: int = 48) -> QRect:
    return QRect(rect.x() + 16, rect.y() + 20, size, size)


class SkeletonList(QWidget):
    """Lightweight placeholder rows or cards shown while content or pages are loading."""

    def __init__(self, parent: QWidget | None = None, *, rows: int = 5, scrollbar: QScrollBar | None = None):
        super().__init__(parent)
        self._rows = rows
        self._scrollbar = scrollbar
        self._layout_mode = "tiles"
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._tick)

    def set_layout_mode(self, mode: str) -> None:
        mode = "cards" if mode == "cards" else "tiles"
        if mode != self._layout_mode:
            self._layout_mode = mode
            self.update()

    def _tick(self) -> None:
        if reduced_motion(self):
            self._timer.stop()
            return
        self._phase = (self._phase + 1) % 20
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not reduced_motion(self):
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _paint_card_skeletons(self, painter: QPainter, w: int, base_alpha: int, muted_alpha: int) -> None:
        gap = theme.CONTENT_CARD_GAP
        card_h = theme.CONTENT_CARD_HEIGHT
        banner_h = theme.CONTENT_BANNER_HEIGHT
        columns = max(1, (w + gap) // 272)
        cell_w = max(192, w // columns)
        card_w = max(180, cell_w - gap)
        row_count = max(1, min(3, ceil(self.height() / (card_h + gap))))
        btn_radius = float(theme.scaled_radius(theme.RADIUS_BUTTON))
        card_radius = float(theme.scaled_radius(theme.RADIUS_CARD))
        for r in range(row_count):
            y = r * (card_h + gap)
            for c in range(columns):
                x = c * cell_w
                bounds = QRectF(x, y, card_w, card_h).adjusted(0, 0, -1, -1)
                paint_glass(self, painter, radius=theme.RADIUS_CARD, bounds=bounds)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, muted_alpha))
                inner_banner = QRectF(bounds.left() + 1.0, bounds.top() + 1.0,
                                      max(1.0, bounds.width() - 2.0), float(banner_h))
                painter.save()
                clip = QPainterPath()
                clip.addRoundedRect(bounds.adjusted(1, 1, -1, -1), max(1.0, card_radius - 1.0), max(1.0, card_radius - 1.0))
                painter.setClipPath(clip)
                painter.drawRect(inner_banner)
                painter.restore()
                pad_x = 14
                icon_top = int(bounds.top()) + banner_h + 10
                icon_rect = QRectF(bounds.left() + pad_x, icon_top, 38, 38)
                painter.setBrush(QColor(255, 255, 255, base_alpha))
                painter.drawRoundedRect(icon_rect, btn_radius, btn_radius)
                text_left = icon_rect.right() + 10
                text_w = max(40.0, bounds.right() - pad_x - text_left)
                painter.drawRoundedRect(QRectF(text_left, icon_top + 2, min(140.0, text_w * 0.72), 13), 4, 4)
                painter.setBrush(QColor(255, 255, 255, muted_alpha))
                painter.drawRoundedRect(QRectF(text_left, icon_top + 22, min(100.0, text_w * 0.52), 10), 4, 4)
                desc_top = icon_top + 48
                desc_w = max(60.0, bounds.width() - 2 * pad_x)
                painter.drawRoundedRect(QRectF(bounds.left() + pad_x, desc_top, desc_w * 0.9, 10), 4, 4)
                painter.drawRoundedRect(QRectF(bounds.left() + pad_x, desc_top + 18, desc_w * 0.68, 10), 4, 4)
                painter.setBrush(QColor(255, 255, 255, base_alpha))
                painter.drawRoundedRect(QRectF(bounds.right() - pad_x - 34, bounds.bottom() - 46, 34, 34), btn_radius, btn_radius)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pulse = abs(self._phase - 10) / 10.0
        base_alpha = round(14 + 12 * pulse)
        muted_alpha = round(9 + 8 * pulse)
        gutter = self._scrollbar.sizeHint().width() if self._scrollbar is not None else 0
        w = max(1, self.width() - gutter)
        if self._layout_mode == "cards":
            self._paint_card_skeletons(painter, w, base_alpha, muted_alpha)
            return
        row_h = theme.CONTENT_TILE_HEIGHT
        count = min(self._rows, ceil(self.height() / row_h))
        for i in range(count):
            y = i * row_h
            row = QRect(0, y, w, row_h)
            paint_glass(self, painter, radius=theme.RADIUS_CARD, bounds=QRectF(row.adjusted(0, 0, -1, -theme.CONTENT_ROW_GAP)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, base_alpha))
            icon = content_tile_icon_rect(row)
            painter.drawRoundedRect(QRectF(icon), theme.RADIUS_BUTTON, theme.RADIUS_BUTTON)
            left = icon.right() + 16
            max_bar = max(120, w - left - 76)
            title_w = min(220, max_bar * 0.42)
            desc_w = min(460, max_bar * 0.85)
            meta_w = min(170, max_bar * 0.30)
            painter.drawRoundedRect(QRectF(left, y + 16, title_w, 13), 4, 4)
            painter.setBrush(QColor(255, 255, 255, muted_alpha))
            painter.drawRoundedRect(QRectF(left, y + 39, desc_w, 11), 4, 4)
            painter.drawRoundedRect(QRectF(left, y + 61, meta_w, 10), 4, 4)


class _RadialRevealOverlay(QWidget):
    """Keep the outgoing frame visible outside a feathered opening onto the live tab."""

    FEATHER_ROWS = 112

    def __init__(self, parent: QWidget, frame: QImage, origin: QPointF, feather: float):
        super().__init__(parent)
        self._frame = frame
        self._frame_size = parent.size()
        self._strip = QImage()
        self._origin = origin
        self._feather = feather
        self._progress = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.fit_parent()

    def fit_parent(self) -> None:
        bounds = self.parentWidget().rect()
        width, height = bounds.width(), bounds.height()
        x, y = self._origin.x(), self._origin.y()
        self._start_radius = hypot(max(0.0, -x, x - width), max(0.0, -y, y - height))
        self._end_radius = hypot(max(abs(x), abs(width - x)), max(abs(y), abs(height - y))) + self._feather
        self.setGeometry(bounds)

    def _radius(self, progress: float) -> float:
        return max(1.0, self._start_radius + (self._end_radius - self._start_radius) * progress)

    def _disk(self, radius: float) -> QRegion:
        x, y = self._origin.x() - radius, self._origin.y() - radius
        bounds = QRectF(x, y, radius * 2, radius * 2).toAlignedRect()
        return QRegion(bounds, QRegion.RegionType.Ellipse)

    def opening(self) -> QRegion:
        if self._progress <= 0.0:
            return QRegion()
        return self._disk(self._radius(self._progress) + 2).intersected(self.rect())

    def set_progress(self, progress: float) -> None:
        if progress == self._progress:
            return
        old_radius, new_radius = self._radius(self._progress), self._radius(progress)
        self._progress = progress
        # Only the union of the old and new feather can change between frames.
        damage = self._disk(max(old_radius, new_radius) + 2)
        inner = min(old_radius, new_radius) - self._feather - 2
        if inner > 0:
            damage -= self._disk(inner)
        self.update(damage.intersected(self.rect()))

    @performance.timed("navigation.animation_paint")
    def paintEvent(self, event) -> None:
        if self._progress >= 1.0 or self._frame.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._progress <= 0.0:
            painter.drawImage(QPoint(), self._frame)
            return
        radius = self._radius(self._progress)
        inner = max(0.0, radius - self._feather)
        dirty = event.region().intersected(QRect(QPoint(), self._frame_size))
        opening = self._disk(radius)
        solid = dirty - opening
        if not solid.isEmpty():
            painter.setClipRegion(solid)
            painter.drawImage(QPoint(), self._frame)
        feather = dirty.intersected(opening)
        if inner:
            feather -= self._disk(inner)
        if not feather.isEmpty():
            self._paint_feather(painter, feather, radius, inner)

    def _paint_feather(self, painter: QPainter, feather: QRegion, radius: float, inner: float) -> None:
        gradient = QRadialGradient(self._origin, radius)
        gradient.setColorAt(0.0, Qt.GlobalColor.transparent)
        if inner:
            gradient.setColorAt(inner / radius, Qt.GlobalColor.transparent)
        gradient.setColorAt(1.0, Qt.GlobalColor.black)
        if self._strip.isNull():
            self._strip = QImage(self._frame.width(), min(self.FEATHER_ROWS, self._frame.height()),
                                 QImage.Format.Format_ARGB32_Premultiplied)
        if self._strip.isNull():
            return
        scale_x = self._frame.width() / self._frame_size.width()
        scale_y = self._frame.height() / self._frame_size.height()
        rows = max(1, int(self._strip.height() / scale_y))
        bounds = feather.boundingRect()
        # Reuse a small strip for the alpha blend. The stable parts of the page need no mask.
        with QPainter(self._strip) as mask:
            for top in range(bounds.top(), bounds.bottom() + 1, rows):
                strip = QRect(bounds.left(), top, bounds.width(), min(rows, bounds.bottom() - top + 1))
                clip = feather.intersected(strip)
                if clip.isEmpty():
                    continue
                mask.save()
                mask.scale(scale_x, scale_y)
                mask.translate(0, -top)
                mask.setClipRect(clip.boundingRect().adjusted(-2, -2, 2, 2))
                mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                mask.drawImage(QRect(QPoint(), self._frame_size), self._frame)
                mask.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                mask.fillRect(strip.adjusted(-2, -2, 2, 2), gradient)
                mask.restore()
                painter.setClipRegion(clip)
                painter.drawImage(QRectF(0, top, self._frame_size.width(), strip.height()), self._strip,
                                  QRectF(0, 0, self._strip.width(), strip.height() * scale_y))

    @property
    def buffer_bytes(self) -> int:
        return self._frame.sizeInBytes() + self._strip.sizeInBytes()

    def release(self) -> None:
        self._frame = self._strip = QImage()


class RadialPageReveal(QObject):
    """Reveal a live incoming tab over a bounded frame of the outgoing tab."""

    # Keep text at native resolution through 4K. Skip oversized captures.
    MAX_FRAME_PIXELS = 4096 * 2160

    def __init__(self, parent: QObject | None = None, *, duration_ms: int = 430, feather_px: float = 68.0):
        super().__init__(parent)
        self._feather = max(1.0, feather_px)
        self._overlay: _RadialRevealOverlay | None = None
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(duration_ms)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._anim.valueChanged.connect(self._advance)
        self._anim.finished.connect(self.stop)

    def reveal(self, container: QWidget, *, origin: QPoint | None = None,
               backdrop: Callable[[QPainter], None] | None = None) -> None:
        if not container.isVisible() or container.size().isEmpty() or reduced_motion(container):
            self.stop()
            return
        # Capture the visible composition before removing an interrupted reveal.
        frame = self._capture_outgoing(container, backdrop)
        self.stop()
        if frame.isNull():
            return
        point = QPointF(origin if origin is not None else container.rect().center())
        self._overlay = _RadialRevealOverlay(container, frame, point, self._feather)
        container.installEventFilter(self)
        self.raise_overlay()
        self._overlay.show()
        self._anim.start()

    @performance.timed("navigation.capture_outgoing")
    def _capture_outgoing(self, container: QWidget, backdrop: Callable[[QPainter], None] | None) -> QImage:
        outgoing = self._overlay
        if (outgoing is not None and outgoing.parentWidget() is container
                and outgoing._frame_size == container.size()
                and outgoing._frame.devicePixelRatio() == container.devicePixelRatioF()):
            visible = outgoing.opening()
            if visible.isEmpty():
                return QImage(outgoing._frame)
        else:
            outgoing = None
            visible = QRegion(container.rect())
        width, height = container.width(), container.height()
        scale = container.devicePixelRatioF()
        pixels = round(width * scale), round(height * scale)
        if pixels[0] * pixels[1] > self.MAX_FRAME_PIXELS:
            return QImage()
        frame = QImage(*pixels, QImage.Format.Format_RGB32)
        if frame.isNull():
            return frame
        frame.setDevicePixelRatio(scale)
        if outgoing is None:
            frame.fill(QColor(SURFACE))
        with QPainter(frame) as painter:
            if outgoing is not None:
                # Preserve the area that the current sweep has yet to reach.
                painter.drawImage(QPoint(), outgoing._frame)
                painter.setClipRegion(visible)
            if backdrop is not None:
                backdrop(painter)
            elif outgoing is not None:
                painter.fillRect(container.rect(), QColor(SURFACE))
            container.render(painter, visible.boundingRect().topLeft(), visible, QWidget.RenderFlag.DrawChildren)
        return frame

    @property
    def buffer_bytes(self) -> int:
        return self._overlay.buffer_bytes if self._overlay is not None else 0

    def raise_overlay(self) -> None:
        if self._overlay is not None:
            self._overlay.raise_()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._overlay is not None and watched is self._overlay.parent():
            if event.type() == QEvent.Type.Hide:
                self.stop()
            elif event.type() == QEvent.Type.Resize:
                self._overlay.fit_parent()
        return super().eventFilter(watched, event)

    def _advance(self, value: object) -> None:
        if self._overlay is not None:
            self._overlay.set_progress(float(value))

    def stop(self) -> None:
        self._anim.stop()
        if self._overlay is not None:
            overlay, self._overlay = self._overlay, None
            overlay.parent().removeEventFilter(self)
            overlay.hide()
            overlay.release()
            overlay.deleteLater()


class _ScrollAxis:
    """State for one smooth-scrolling scrollbar axis."""

    def __init__(self, bar: QScrollBar):
        self.bar = bar
        self.current = float(bar.value())
        self.target = float(bar.value())
        self.active = False


class SmoothScrollFilter(QObject):
    """Exponential-glide scroll filter with 1:1 touchpad passthrough and keyboard support."""

    _default_step_px = SCROLL_DISTANCE_STEPS[DEFAULT_SCROLL_DISTANCE]

    @classmethod
    def set_scroll_distance(cls, distance: object) -> None:
        name = distance if isinstance(distance, str) else DEFAULT_SCROLL_DISTANCE
        cls._default_step_px = SCROLL_DISTANCE_STEPS.get(name, SCROLL_DISTANCE_STEPS[DEFAULT_SCROLL_DISTANCE])

    def __init__(
        self,
        area: QAbstractScrollArea,
        *,
        step_px: float | None = None,
        decay: float = 20.0,
    ):
        super().__init__(area)
        self._area = area
        self._step_px = step_px
        self._decay = decay
        self._internal_set = False
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._axes: dict[Qt.Orientation, _ScrollAxis] = {
            Qt.Orientation.Vertical: _ScrollAxis(area.verticalScrollBar()),
            Qt.Orientation.Horizontal: _ScrollAxis(area.horizontalScrollBar()),
        }
        for axis in self._axes.values():
            axis.bar.valueChanged.connect(lambda val, a=axis: self._on_bar_changed(a, val))
            axis.bar.sliderPressed.connect(lambda a=axis: self._sync_axis(a))
            axis.bar.rangeChanged.connect(lambda lo, hi, a=axis: self._on_range_changed(a, lo, hi))
        area.viewport().installEventFilter(self)
        area.installEventFilter(self)

    def _set_bar_value(self, axis: _ScrollAxis, value: int) -> None:
        if value != axis.bar.value():
            self._internal_set = True
            try:
                axis.bar.setValue(value)
            finally:
                self._internal_set = False

    def _tick(self) -> None:
        dt = min(max(self._elapsed.restart() / 1000.0, 0.001), 0.05)
        alpha = 1.0 - exp(-self._decay * dt)
        any_active = False
        for axis in self._axes.values():
            if not axis.active:
                continue
            diff = axis.target - axis.current
            if abs(diff) < 1.0:
                axis.current = axis.target
                axis.active = False
            else:
                axis.current += diff * alpha
                any_active = True
            self._set_bar_value(axis, round(axis.current))
        if not any_active:
            self._timer.stop()

    def _ensure_running(self) -> None:
        if not self._timer.isActive():
            self._elapsed.start()
            self._timer.start()

    def _on_bar_changed(self, axis: _ScrollAxis, value: int) -> None:
        if not self._internal_set:
            axis.active = False
            axis.current = float(value)
            axis.target = float(value)
            if not any(a.active for a in self._axes.values()):
                self._timer.stop()

    def _sync_axis(self, axis: _ScrollAxis) -> None:
        axis.active = False
        val = float(axis.bar.value())
        axis.current = val
        axis.target = val
        if not any(a.active for a in self._axes.values()):
            self._timer.stop()

    def _on_range_changed(self, axis: _ScrollAxis, lo: int, hi: int) -> None:
        f_lo, f_hi = float(lo), float(hi)
        axis.current = min(max(axis.current, f_lo), f_hi)
        axis.target = min(max(axis.target, f_lo), f_hi)

    @staticmethod
    def _has_range(axis: _ScrollAxis) -> bool:
        return axis.bar.maximum() > axis.bar.minimum()

    @staticmethod
    def _at_boundary(axis: _ScrollAxis, delta_px: float) -> bool:
        if delta_px > 0:
            return axis.target <= axis.bar.minimum() and axis.bar.value() <= axis.bar.minimum()
        if delta_px < 0:
            return axis.target >= axis.bar.maximum() and axis.bar.value() >= axis.bar.maximum()
        return True

    def _apply_pixel_delta(self, axis: _ScrollAxis, delta_px: float) -> bool:
        if delta_px == 0 or not self._has_range(axis):
            return False
        if self._at_boundary(axis, delta_px):
            return False
        axis.active = False
        if not any(a.active for a in self._axes.values()):
            self._timer.stop()
        lo, hi = float(axis.bar.minimum()), float(axis.bar.maximum())
        new_val = min(max(axis.current - delta_px, lo), hi)
        axis.current = new_val
        axis.target = new_val
        self._set_bar_value(axis, round(new_val))
        return True

    def _glide_by(self, axis: _ScrollAxis, delta_px: float) -> bool:
        if delta_px == 0 or not self._has_range(axis):
            return False
        if self._at_boundary(axis, delta_px):
            return False
        if not axis.active:
            axis.current = float(axis.bar.value())
            axis.target = axis.current
        lo, hi = float(axis.bar.minimum()), float(axis.bar.maximum())
        max_lead = max(float(axis.bar.pageStep()) * 1.5, 420.0)
        new_target = min(max(axis.target - delta_px, lo), hi)
        new_target = min(max(new_target, axis.current - max_lead), axis.current + max_lead)
        axis.target = min(max(new_target, lo), hi)
        axis.active = True
        self._ensure_running()
        return True

    def _glide_to(self, axis: _ScrollAxis, target_val: float) -> bool:
        if not self._has_range(axis):
            return False
        if not axis.active:
            axis.current = float(axis.bar.value())
        lo, hi = float(axis.bar.minimum()), float(axis.bar.maximum())
        axis.target = min(max(target_val, lo), hi)
        if abs(axis.target - axis.current) < 1.0:
            return False
        axis.active = True
        self._ensure_running()
        return True

    def _handle_key_press(self, event: QEvent) -> bool:
        if isinstance(self._area, _DropdownListView):
            return False
        if event.modifiers() != Qt.KeyboardModifier.NoModifier:
            return False
        key = event.key()
        v_axis = self._axes[Qt.Orientation.Vertical]
        h_axis = self._axes[Qt.Orientation.Horizontal]
        page = float(max(v_axis.bar.pageStep() - 24, 48))

        if key == Qt.Key.Key_PageDown:
            return self._glide_by(v_axis, -page)
        if key == Qt.Key.Key_PageUp:
            return self._glide_by(v_axis, page)

        if not isinstance(self._area, QScrollArea):
            return False
        if key == Qt.Key.Key_Down:
            return self._glide_by(v_axis, -64.0)
        if key == Qt.Key.Key_Up:
            return self._glide_by(v_axis, 64.0)
        if key == Qt.Key.Key_Right:
            return self._glide_by(h_axis, -64.0)
        if key == Qt.Key.Key_Left:
            return self._glide_by(h_axis, 64.0)
        if key == Qt.Key.Key_Home:
            return self._glide_to(v_axis, float(v_axis.bar.minimum()))
        if key == Qt.Key.Key_End:
            return self._glide_to(v_axis, float(v_axis.bar.maximum()))
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype not in (QEvent.Type.Wheel, QEvent.Type.KeyPress):
            return False
        try:
            area = self._area
            viewport = area.viewport()
        except RuntimeError:
            return False

        if watched in (area, viewport) and etype == QEvent.Type.KeyPress:
            if self._handle_key_press(event):
                event.accept()
                return True
            return False

        if watched is viewport and etype == QEvent.Type.Wheel:
            pixel = event.pixelDelta()
            if not pixel.isNull():
                v_axis = self._axes[Qt.Orientation.Vertical]
                h_axis = self._axes[Qt.Orientation.Horizontal]
                handled = False
                if pixel.y() != 0:
                    target = v_axis if self._has_range(v_axis) else h_axis
                    handled = self._apply_pixel_delta(target, float(pixel.y())) or handled
                if pixel.x() != 0:
                    handled = self._apply_pixel_delta(h_axis, float(pixel.x())) or handled
                if handled:
                    event.accept()
                    return True
                return False

            angle = event.angleDelta()
            step_px = self._default_step_px if self._step_px is None else self._step_px
            v_axis = self._axes[Qt.Orientation.Vertical]
            h_axis = self._axes[Qt.Orientation.Horizontal]
            handled = False
            if (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and angle.y() != 0
                and angle.x() == 0
                and self._has_range(h_axis)
            ):
                handled = self._glide_by(h_axis, (angle.y() / 120.0) * step_px)
            else:
                if angle.y() != 0:
                    target = v_axis if self._has_range(v_axis) else h_axis
                    handled = self._glide_by(target, (angle.y() / 120.0) * step_px) or handled
                if angle.x() != 0:
                    handled = self._glide_by(h_axis, (angle.x() / 120.0) * step_px) or handled
            if handled:
                event.accept()
                return True
            return False
        return super().eventFilter(watched, event)


def enable_smooth_scroll(
    area: QAbstractScrollArea,
    *,
    step_px: float | None = None,
    decay: float = 20.0,
) -> SmoothScrollFilter:
    """Attach exponential-glide smooth scrolling to a QScrollArea, QListView, or QTextBrowser."""
    existing = getattr(area, "_smooth_scroll_filter", None)
    if isinstance(existing, SmoothScrollFilter):
        return existing
    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        area.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    filt = SmoothScrollFilter(area, step_px=step_px, decay=decay)
    area._smooth_scroll_filter = filt
    return filt


class _ViewportFadeOverlay(QWidget):
    """Softly fade a horizontal edge of a scrollable viewport into its background."""

    _edge = "bottom"

    def __init__(self, area: QAbstractScrollArea, *, hide_at_end: bool = False):
        super().__init__(area)
        self._area = area
        self._viewport = area.viewport()
        self._hide_at_end = hide_at_end
        self._inset_source: ArtworkBackground | None = None
        self._strip_key: tuple | None = None
        self._strip_pixmap: QPixmap | None = None
        self._opacity = 0.0 if (self._edge == "top" or self._hide_at_end) else 1.0
        self._target_visible = False
        self._fade_anim: QVariantAnimation | None = None
        if self._edge == "top" or self._hide_at_end:
            self._fade_anim = QVariantAnimation(self)
            self._fade_anim.setDuration(160)
            self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._fade_anim.valueChanged.connect(self._on_fade_step)
            self._fade_anim.finished.connect(self._on_fade_finished)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        self._viewport.installEventFilter(self)
        bar = area.verticalScrollBar()
        bar.rangeChanged.connect(self._sync_geometry)
        if self._edge == "top" or self._hide_at_end:
            bar.valueChanged.connect(self._sync_geometry)
        self._sync_geometry()

    def _on_fade_step(self, value: object) -> None:
        self._opacity = float(value)
        self.update()

    def _on_fade_finished(self) -> None:
        if not self._target_visible and self._opacity <= 0.01:
            self.hide()

    def _set_target_visible(self, visible: bool) -> None:
        anim_running = self._fade_anim is not None and self._fade_anim.state() == QAbstractAnimation.State.Running
        if visible == self._target_visible and (
            (visible and self.isVisible() and (self._opacity >= 0.99 or anim_running))
            or (not visible and (not self.isVisible() or anim_running))
        ):
            return
        self._target_visible = visible
        if self._fade_anim is None or reduced_motion(self):
            self._opacity = 1.0 if visible else 0.0
            if visible:
                if not self.isVisible():
                    self.show()
                self.raise_()
            else:
                self.hide()
            return
        self._fade_anim.stop()
        if visible:
            if not self.isVisible():
                self._opacity = 0.0
                self.show()
            self.raise_()
            self._fade_anim.setStartValue(self._opacity)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
        else:
            if not self.isVisible():
                self._opacity = 0.0
                return
            self._fade_anim.setStartValue(self._opacity)
            self._fade_anim.setEndValue(0.0)
            self._fade_anim.start()

    def _set_inset_source(self, source: ArtworkBackground | None) -> None:
        if self._inset_source is not None:
            self._inset_source.bottom_inset_changed.disconnect(self._sync_geometry)
        self._inset_source = source
        if source is not None:
            source.bottom_inset_changed.connect(self._sync_geometry)

    def sync(self) -> None:
        self._sync_geometry()

    def _sync_geometry(self, *_args) -> None:
        try:
            vp = self._area.viewport()
            if vp is None or vp.width() <= 0 or vp.height() <= 0:
                return
            bar = self._area.verticalScrollBar()
            has_scroll = vp.isVisible() and bar.maximum() > bar.minimum()
            if self._edge == "top":
                has_scroll = has_scroll and bar.value() > bar.minimum()
            elif self._hide_at_end:
                has_scroll = has_scroll and bar.value() < bar.maximum()
            if not has_scroll:
                self._set_inset_source(None)
                self._set_target_visible(False)
                return
            vp_geo = vp.geometry()
            preferred_h = max(20, min(32, round(vp_geo.height() * 0.07)))
            if self._edge == "top":
                fade_h = min(vp_geo.height(), preferred_h)
                if fade_h <= 0:
                    self._set_target_visible(False)
                    return
                target_rect = QRect(vp_geo.x(), vp_geo.y(), vp_geo.width(), fade_h)
            else:
                if self._inset_source is None:
                    source = find_artwork_background(self)
                    if source is not None and source.isAncestorOf(self) and source.window() is self.window():
                        self._set_inset_source(source)
                bottom = vp_geo.y() + vp_geo.height()
                source = self._inset_source
                if source is not None and source.bottom_inset:
                    progress_top = self._area.mapFrom(source, QPoint(0, source.height() - source.bottom_inset)).y()
                    bottom = min(bottom, progress_top)
                fade_h = min(bottom - vp_geo.y(), preferred_h)
                if fade_h <= 0:
                    self._set_target_visible(False)
                    return
                target_rect = QRect(vp_geo.x(), bottom - fade_h, vp_geo.width(), fade_h)
            if self.geometry() != target_rect:
                self.setGeometry(target_rect)
            self._set_target_visible(True)
        except RuntimeError:
            return

    def eventFilter(self, watched, event) -> bool:
        if watched is self._viewport:
            try:
                if event.type() == QEvent.Type.Resize:
                    self._sync_geometry()
                elif event.type() == QEvent.Type.Show:
                    self._sync_geometry()
                    QTimer.singleShot(0, self._sync_geometry)
                elif event.type() == QEvent.Type.Hide:
                    self._set_inset_source(None)
                    self._target_visible = False
                    if self._fade_anim is not None:
                        self._fade_anim.stop()
            except RuntimeError:
                return False
        return False

    def hideEvent(self, event) -> None:
        self._strip_key = self._strip_pixmap = None
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        if self.width() <= 0 or self.height() <= 0:
            return
        source = find_artwork_background(self)
        panel = self._area.parentWidget()
        while panel is not None and not isinstance(panel, GlassPanel):
            panel = None if panel.isWindow() else panel.parentWidget()
        panel_key = None
        if panel is not None:
            panel_origin = self.mapTo(panel, QPoint())
            appearance = source.appearance if source is not None else theme.DEFAULT_APPEARANCE
            panel_key = (panel.rect(), panel_origin, panel._radius, panel._opacity,
                         appearance.corner_scale, appearance.opacity_offset)
        dpr = self.devicePixelRatioF()
        origin = source.mapFromGlobal(self.mapToGlobal(QPoint(0, 0))) if source is not None else QPoint(0, 0)
        art_key = (
            (
                source.artwork_revision,
                source.width(),
                source.height(),
                source._home_shading,
                round(source._frost_progress, 2),
                theme.ACTIVE_BG,
            )
            if source is not None else None
        )
        fading = bool(source is not None and source.is_fading)
        key = (self._edge, self.width(), self.height(), dpr, origin.x(), origin.y(), art_key, panel_key)
        if fading or key != self._strip_key or self._strip_pixmap is None:
            size = (max(1, ceil(self.width() * dpr)), max(1, ceil(self.height() * dpr)), dpr)
            strip = self._strip_pixmap
            if strip is None or (strip.width(), strip.height(), strip.devicePixelRatio()) != size:
                strip = QPixmap(size[0], size[1])
                strip.setDevicePixelRatio(dpr)
            strip.fill(Qt.GlobalColor.transparent)
            p = QPainter(strip)
            if source is not None:
                p.save()
                p.translate(-origin.x(), -origin.y())
                source.paint_current_artwork(p)
                p.restore()
            if panel is not None:
                p.save()
                p.translate(-panel_origin.x(), -panel_origin.y())
                panel.paint_surface(p)
                p.restore()
            elif source is None:
                p.fillRect(QRectF(self.rect()), QColor(theme.ACTIVE_BG))
            mask = QLinearGradient(0, 0, 0, self.height())
            if self._edge == "top":
                mask.setColorAt(0.0, QColor(0, 0, 0, 255))
                mask.setColorAt(1.0, QColor(0, 0, 0, 0))
            else:
                mask.setColorAt(0.0, QColor(0, 0, 0, 0))
                mask.setColorAt(1.0, QColor(0, 0, 0, 255))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.fillRect(QRectF(self.rect()), mask)
            p.end()
            self._strip_key = None if fading else key
            self._strip_pixmap = strip
        if self._opacity <= 0.0:
            return
        painter = QPainter(self)
        if self._opacity < 1.0:
            painter.setOpacity(self._opacity)
        painter.drawPixmap(0, 0, self._strip_pixmap)


class BottomFadeOverlay(_ViewportFadeOverlay):
    """Softly fade the bottom edge of a scrollable viewport into its background."""

    _edge = "bottom"


class TopFadeOverlay(_ViewportFadeOverlay):
    """Softly fade the top edge of a scrollable viewport when scrolled past the top."""

    _edge = "top"


def attach_bottom_fade(area: QAbstractScrollArea, *, hide_at_end: bool = False) -> BottomFadeOverlay:
    """Attach a bottom-edge fade overlay to a QListView, QTextBrowser, or QScrollArea."""
    existing = getattr(area, "_bottom_fade_overlay", None)
    if isinstance(existing, BottomFadeOverlay):
        return existing
    overlay = BottomFadeOverlay(area, hide_at_end=hide_at_end)
    area._bottom_fade_overlay = overlay
    return overlay


def attach_top_fade(area: QAbstractScrollArea) -> TopFadeOverlay:
    """Attach a top-edge fade overlay to a QListView or QScrollArea."""
    existing = getattr(area, "_top_fade_overlay", None)
    if isinstance(existing, TopFadeOverlay):
        return existing
    overlay = TopFadeOverlay(area)
    area._top_fade_overlay = overlay
    return overlay


class SlidingTabBar(QWidget):
    """Horizontal tab strip with a SideRail-style sliding accent pill behind the active tab."""

    def __init__(self, parent: QWidget | None = None, *, spacing: int = 2):
        super().__init__(parent)
        self._accent = theme.DEFAULT_ACCENT
        self._active_button: QAbstractButton | None = None
        self._pill_x = 0.0
        self._pill_w = 0.0
        self._start_x = 0.0
        self._start_w = 0.0
        self._target_x = 0.0
        self._target_w = 0.0
        self._pill_initialized = False

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_step)
        self._anim.finished.connect(self._on_finished)

    def add_tab(self, button: QAbstractButton) -> None:
        button.setProperty("sliding", True)
        button.toggled.connect(lambda checked, btn=button: self.set_active_button(btn) if checked else None)
        self._layout.addWidget(button)
        if button.isChecked():
            self.set_active_button(button, animate=False)

    def set_accent(self, accent: str) -> None:
        if self._accent != accent:
            self._accent = accent
            self.update()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self.set_accent(colors.get("btn_primary", theme.DEFAULT_ACCENT))

    def _on_step(self, value: object) -> None:
        t = float(value)
        self._pill_x = self._start_x + (self._target_x - self._start_x) * t
        self._pill_w = self._start_w + (self._target_w - self._start_w) * t
        self.update()

    def _on_finished(self) -> None:
        self._pill_x = self._target_x
        self._pill_w = self._target_w
        self.update()

    def set_active_button(self, button: QAbstractButton | None, *, animate: bool = True) -> None:
        self._active_button = button
        if button is None:
            self.update()
            return
        tx, tw = float(button.x()), float(button.width())
        if not animate or reduced_motion(self) or not self.isVisible() or not self._pill_initialized or tw <= 0:
            self._anim.stop()
            self._pill_x = self._target_x = tx
            self._pill_w = self._target_w = tw
            self._pill_initialized = tw > 0
            self.update()
            return
        if abs(tx - self._target_x) < 0.5 and abs(tw - self._target_w) < 0.5:
            return
        self._anim.stop()
        self._start_x, self._start_w = self._pill_x, self._pill_w
        self._target_x, self._target_w = tx, tw
        self._anim.start()

    def sync_active(self) -> None:
        if self._active_button is not None and self._anim.state() != QAbstractAnimation.State.Running:
            self._pill_x = self._target_x = float(self._active_button.x())
            self._pill_w = self._target_w = float(self._active_button.width())
            self._pill_initialized = self._pill_w > 0
            self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._active_button is not None:
            QTimer.singleShot(0, self.sync_active)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.sync_active()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        paint_glass(self, painter, radius=theme.RADIUS_BUTTON)
        if self._active_button is None or not self._pill_initialized or self._pill_w <= 0:
            return
        paint_accent_card(
            self,
            painter,
            QRectF(self._pill_x, 0.0, self._pill_w, float(self.height())),
            radius=theme.RADIUS_BUTTON,
            accent=QColor(self._accent),
            border=True,
        )
