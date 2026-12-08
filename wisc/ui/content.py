"""Shared, virtualized Qt content lists, bounded artwork, and readable documents."""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import OrderedDict
from math import ceil, hypot, isqrt
from pathlib import Path
import sys
from time import monotonic
from typing import Any

from PyQt6.QtCore import (
    QAbstractListModel, QModelIndex, QPersistentModelIndex, QPoint, QRect, QRectF, QSize,
    QSortFilterProxyModel, Qt, QTimer, QUrl, QVariantAnimation, pyqtSignal, QObject,
)
from PyQt6.QtGui import (
    QColor, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
    QTextCharFormat, QTextCursor, QTextDocument,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QListView, QPushButton, QScrollBar, QSizePolicy,
    QStyle, QStyledItemDelegate, QStyleOptionButton, QTextBrowser, QWidget,
)

from wisc.mods.markdown import normalize_mod_markdown
from wisc.ui import performance, theme
from wisc.ui.icons import ui_icon
from wisc.ui.components import (
    REVEAL_TOTAL_MS, GlassButton, GlassMenu, attach_bottom_fade, attach_top_fade,
    build_profile_actions_menu, compose_profile_surface, draw_cover,
    enable_smooth_scroll, paint_glass, paint_glass_border, paint_inset_glass, paint_profile_actions,
    paint_profile_caption, paint_switch,
    profile_surface_image_keys,
    reduced_motion, reveal_wave_sample, reveal_wave_window, text_label,
)
from wisc.ui.content_text import ContentTextRenderer, TEXT_FLAGS
from wisc.ui.images import ContentImages, ImageStore, blur_image
from wisc.ui.theme import GLASS_OPACITY, MUTED, TEXT, ui_font


def format_size(value: int | None) -> str:
    if value is None:
        return "Size unavailable"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def format_downloads(value: int) -> str:
    for divisor, unit in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if value >= divisor:
            return f"{value / divisor:.1f}".rstrip("0").rstrip(".") + unit
    return str(value)


@dataclass(frozen=True)
class ContentAction:
    key: str
    label: str
    enabled: bool = True
    primary: bool = False
    switch: bool = False


@dataclass(frozen=True)
class ContentItem:
    key: str
    title: str
    description: str = ""
    details: str = ""
    icon: str | bytes | None = None
    actions: tuple[ContentAction, ...] = ()
    checked: bool | None = None
    payload: Any = field(default=None, compare=False)
    search_text: str = ""
    banner: str | bytes | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "search_text", " ".join(
            (self.title, self.description, self.details, self.search_text)
        ).casefold())


ITEM_ROLE = int(Qt.ItemDataRole.UserRole) + 1
KEY_ROLE = ITEM_ROLE + 1


class ContentListModel(QAbstractListModel):
    action_requested = pyqtSignal(object, str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.items: list[ContentItem] = []

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None
        item = self.items[index.row()]
        if role == ITEM_ROLE:
            return item
        if role == KEY_ROLE:
            return item.key
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return " · ".join(filter(None, (item.title, item.description, item.details)))
        if role == Qt.ItemDataRole.ToolTipRole:
            return item.title + ("\n" + item.description if item.description else "")
        if role == Qt.ItemDataRole.CheckStateRole and item.checked is not None:
            return Qt.CheckState.Checked if item.checked else Qt.CheckState.Unchecked
        return None

    def flags(self, index):
        flags = super().flags(index)
        item = index.data(ITEM_ROLE)
        if item is not None and item.checked is not None:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole) -> bool:
        item = index.data(ITEM_ROLE)
        if role == Qt.ItemDataRole.CheckStateRole and item is not None and item.checked is not None:
            self.action_requested.emit(item, "toggle")
            return True
        return False

    def set_items(self, items: list[ContentItem]) -> None:
        if len({item.key for item in items}) != len(items):
            raise ValueError("Content row keys must be unique.")
        if [item.key for item in items] == [item.key for item in self.items]:
            changed = [row for row, item in enumerate(items) if item != self.items[row]]
            self.items = items
            for row in changed:
                self.dataChanged.emit(self.index(row), self.index(row))
        else:
            self.beginResetModel()
            self.items = items
            self.endResetModel()


class ContentFilterModel(QSortFilterProxyModel):
    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.query = ""
        self.state = "all"

    def set_filter(self, query: str, state: str = "all") -> None:
        query = query.strip().casefold()
        if (query, state) != (self.query, self.state):
            self.query, self.state = query, state
            self.beginFilterChange()
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, row: int, parent) -> bool:
        item = self.sourceModel().index(row, 0, parent).data(ITEM_ROLE)
        return (not self.query or self.query in item.search_text) and (
            self.state == "all" or item.checked == (self.state == "enabled")
        )




class ContentItemDelegate(QStyledItemDelegate):
    ICON_SIZE = 48
    HEIGHT = 96

    def __init__(self, view: "ContentList", images: ContentImages):
        super().__init__(view)
        self.view, self.images = view, images
        self.title_font = ui_font(theme.FONT_ROW_TITLE, bold=True)
        self.body_font = ui_font(theme.FONT_BODY)
        self.detail_font = ui_font(theme.FONT_DETAIL)
        self.action_font = ui_font(theme.FONT_DETAIL, bold=True)
        self._text_renderer: ContentTextRenderer | None = None

    def sizeHint(self, option, index) -> QSize:
        return QSize(300, self.HEIGHT)

    def editorEvent(self, event, model, option, index) -> bool:
        # The view owns the painted actions. Qt's default check hitbox would
        # otherwise treat a click on our artwork as a second checkbox action.
        return False

    def action_rects(self, rect: QRect, item: ContentItem) -> list[tuple[ContentAction, QRect]]:
        right = rect.right() - 16
        result = []
        metrics = self.view.fontMetrics()
        for action in reversed(item.actions):
            if action.key == "install" and action.label == "Install":
                width = 38
                bounds = QRect(right - width, rect.y() + 25, width, 38)
            else:
                width = 56 if action.switch else max(68, metrics.horizontalAdvance(action.label) + 24
                                                      + (22 if action.key == "toggle" and item.checked is not None else 0))
                bounds = QRect(right - width, rect.y() + 22, width, 44)
            result.append((action, bounds))
            right -= width + 8
        return list(reversed(result))

    @staticmethod
    def surface_rect(rect: QRect) -> QRectF:
        return QRectF(rect.adjusted(0, 0, -1, -theme.CONTENT_ROW_GAP))

    @classmethod
    def icon_rect(cls, rect: QRect) -> QRect:
        return QRect(rect.x() + 16, rect.y() + 20, cls.ICON_SIZE, cls.ICON_SIZE)

    def _resolve_icon(self, source: str | bytes | None, size: int, painter: QPainter, index: QModelIndex) -> tuple[QPixmap | None, float]:
        if not source:
            return self.images.fallback, 1.0
        limit = ceil(size * painter.device().devicePixelRatioF())
        key = self.images.key(source, limit)
        image = self.images.get(source, limit)
        if image is None:
            if self.images.is_pending(key):
                self.view.watch_image(key, index)
                return None, 0.0
            if self.images.has_failed(key):
                return self.images.fallback, 1.0
            # Not pending and not failed (e.g. hidden view); stay blank until loaded.
            return None, 0.0
        return image, self.view.image_opacity(key)

    def _paint_icon(self, painter: QPainter, icon_rect: QRect, image: QPixmap | None, fade_alpha: float) -> None:
        if image is None or image.isNull():
            return
        fitted = image.size().scaled(icon_rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(QPoint(0, 0), fitted)
        target.moveCenter(icon_rect.center())
        painter.save()
        if fade_alpha < 1.0:
            painter.setOpacity(painter.opacity() * fade_alpha)
        radius = min(float(theme.scaled_radius(theme.RADIUS_BUTTON)), target.width() / 2.0, target.height() / 2.0)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(target), radius, radius)
        painter.setClipPath(clip)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(target, image)
        painter.restore()

    def _paint_text_line(self, painter: QPainter, rect: QRect, text: str, font, color: str) -> None:
        single_line = " ".join(text.split())
        if not single_line or rect.width() <= 0 or rect.height() <= 0:
            return
        # The middle dot is already supported by the Windows UI font.
        if sys.platform == "win32" and not single_line.replace("·", "").isascii():
            if self._text_renderer is None:
                self._text_renderer = ContentTextRenderer.shared(self.images.runner)
                self._text_renderer.ready.connect(self.view.viewport().update)
            if self._text_renderer.paint(painter, rect, single_line, font, color):
                return
        painter.setFont(font)
        painter.setPen(QColor(color))
        value = painter.fontMetrics().elidedText(single_line, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, TEXT_FLAGS, value)

    def _paint_actions(self, painter: QPainter, actions: list[tuple[ContentAction, QRect]], item: ContentItem) -> None:
        accent = self.view.accent
        for action, rect in actions:
            enabled = action.enabled and self.view.actions_enabled
            if action.switch:
                track = QRectF(rect.x() + 6, rect.y() + (rect.height() - 24) / 2.0, 44, 24)
                paint_switch(painter, track, bool(item.checked), accent, enabled=enabled)
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            if action.primary and enabled:
                btn_radius = float(theme.scaled_radius(theme.RADIUS_BUTTON))
                painter.setBrush(accent)
                painter.drawRoundedRect(QRectF(rect), btn_radius, btn_radius)
                paint_glass_border(
                    painter,
                    QRectF(rect),
                    btn_radius,
                    color=theme.glass_border_color(theme.GLASS_PRIMARY_BORDER_ALPHA),
                )
            else:
                paint_inset_glass(self.view.viewport(), painter, radius=theme.RADIUS_BUTTON, bounds=QRectF(rect))
            if action.key == "install" and action.label == "Install":
                ink = self.view.on_accent if action.primary and enabled else QColor(TEXT if enabled else MUTED)
                painter.setPen(QPen(ink, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                cx, cy = rect.center().x(), rect.center().y()
                arrow = QPainterPath()
                arrow.moveTo(cx, cy - 6)
                arrow.lineTo(cx, cy + 2)
                arrow.moveTo(cx - 4, cy - 2)
                arrow.lineTo(cx, cy + 2)
                arrow.lineTo(cx + 4, cy - 2)
                arrow.moveTo(cx - 6, cy + 5)
                arrow.lineTo(cx - 6, cy + 7)
                arrow.lineTo(cx + 6, cy + 7)
                arrow.lineTo(cx + 6, cy + 5)
                painter.drawPath(arrow)
                continue
            painter.setFont(self.action_font)
            if action.key == "toggle" and item.checked is not None:
                check = QStyleOptionButton()
                palette = self.view.palette()
                palette.setColor(QPalette.ColorRole.Highlight, accent)
                check.palette = palette
                check.rect = QRect(rect.x() + 10, rect.y() + (rect.height() - 16) // 2, 16, 16)
                check.state = (QStyle.StateFlag.State_Enabled if enabled else QStyle.StateFlag.State_None) | (
                    QStyle.StateFlag.State_On if item.checked else QStyle.StateFlag.State_Off
                )
                self.view.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox,
                                                check, painter, self.view)
                text_rect = rect.adjusted(30, 0, -6, 0)
            else:
                text_rect = rect
            painter.setPen(self.view.on_accent if action.primary and enabled
                           else QColor(TEXT if enabled else MUTED))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, action.label)

    def paint(self, painter: QPainter, option, index) -> None:
        item = index.data(ITEM_ROLE)
        if item is None:
            return
        bounds = self.surface_rect(option.rect)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        opacity, dy = self.view.item_reveal_transform(option.rect)
        if opacity < 1.0:
            painter.setOpacity(opacity)
        if dy:
            painter.translate(0, dy)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_glass(self.view.viewport(), painter, radius=theme.RADIUS_CARD,
                    opacity=GLASS_OPACITY + (theme.ROW_HOVER_OPACITY if hovered else 0), bounds=bounds)
        image, icon_fade = self._resolve_icon(item.icon, self.ICON_SIZE, painter, index)
        icon_rect = self.icon_rect(option.rect)
        self._paint_icon(painter, icon_rect, image, icon_fade)
        actions = self.action_rects(option.rect, item)
        right = actions[0][1].left() - 16 if actions else option.rect.right() - 16
        left = icon_rect.right() + 16
        width = max(0, right - left)
        for text, font, color, top in (
            (item.title, self.title_font, TEXT, 12),
            (item.description, self.body_font, MUTED, 36),
            (item.details, self.detail_font, MUTED, 60),
        ):
            self._paint_text_line(painter, QRect(left, option.rect.y() + top, width, 20), text, font, color)
        self._paint_actions(painter, actions, item)
        painter.restore()


class ContentCardDelegate(ContentItemDelegate):
    """Card grid delegate for mods, modpacks, shaders, and resource packs."""

    CARD_HEIGHT = 248
    GAP = 12
    BANNER_HEIGHT = 96
    BANNER_LIMIT = 448

    def __init__(self, view: "ContentList", images: ContentImages):
        super().__init__(view, images)
        self._icon_backdrops: OrderedDict[int, QPixmap] = OrderedDict()

    def clear_icon_backdrops(self) -> None:
        self._icon_backdrops.clear()

    def sizeHint(self, option, index) -> QSize:
        grid_w = self.view.gridSize().width()
        return QSize(max(180, (grid_w - self.GAP) if grid_w > 0 else 280), self.CARD_HEIGHT)

    def action_rects(self, rect: QRect, item: ContentItem) -> list[tuple[ContentAction, QRect]]:
        card_bottom = rect.top() + self.CARD_HEIGHT
        right = rect.right() - 14
        btn_h = 34
        btn_y = card_bottom - 12 - btn_h
        result = []
        metrics = QFontMetrics(self.action_font)
        for action in reversed(item.actions):
            if action.key == "install" and action.label == "Install":
                width = 34
            elif action.switch:
                width = 56
            else:
                width = max(64, metrics.horizontalAdvance(action.label) + 20
                            + (22 if action.key == "toggle" and item.checked is not None else 0))
            bounds = QRect(right - width, btn_y, width, btn_h)
            result.append((action, bounds))
            right -= width + 6
        return list(reversed(result))

    def _icon_backdrop(self, icon: QPixmap) -> QPixmap:
        key = icon.cacheKey()
        if (cached := self._icon_backdrops.get(key)) is not None:
            self._icon_backdrops.move_to_end(key)
            return cached
        reduced = icon.toImage().scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio,
                                        Qt.TransformationMode.SmoothTransformation)
        backdrop = QPixmap.fromImage(blur_image(reduced, 2.5))
        self._icon_backdrops[key] = backdrop
        if len(self._icon_backdrops) > 32:
            self._icon_backdrops.popitem(last=False)
        return backdrop

    def _banner_limit(self) -> int:
        grid = self.view.gridSize()
        if grid.isEmpty():
            return self.BANNER_LIMIT
        size = self.view.viewport().size()
        columns = max(1, size.width() // grid.width())
        rows = ceil(size.height() / grid.height()) + 1  # Include partly visible rows.
        cards = columns * rows
        # Leave room for icons and recently scrolled artwork within the shared Mods cache.
        side = isqrt(ImageStore.MOD_BYTES // (6 * cards))
        return max(32, min(self.BANNER_LIMIT, side // 32 * 32))

    def _paint_banner(self, painter: QPainter, card_rect: QRectF, item: ContentItem, index: QModelIndex,
                      icon: QPixmap | None, icon_opacity: float) -> None:
        image = None
        opacity = icon_opacity
        if item.banner and item.banner != item.icon:
            limit = self._banner_limit()
            key = self.images.key(item.banner, limit)
            if not self.images.has_failed(key):
                image = self.images.get(item.banner, limit)
                if image is None:
                    self.view.watch_image(key, index)
                    return
                opacity = self.view.image_opacity(key)
        if image is None:
            if not item.icon or icon is None or icon is self.images.fallback or icon.isNull():
                return
            image = self._icon_backdrop(icon)
        width, height = max(1, int(card_rect.width()) - 2), self.BANNER_HEIGHT
        painter.save()
        painter.translate(int(card_rect.left()) + 1, int(card_rect.top()) + 1)
        painter.setOpacity(painter.opacity() * opacity)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        radius = max(1.0, float(theme.scaled_radius(theme.RADIUS_CARD)) - 1.0)
        rect = QRectF(0.0, 0.0, float(width), float(height))
        clip = QPainterPath()
        clip.moveTo(0.0, float(height))
        clip.lineTo(0.0, radius)
        clip.quadTo(0.0, 0.0, radius, 0.0)
        clip.lineTo(float(width) - radius, 0.0)
        clip.quadTo(float(width), 0.0, float(width), radius)
        clip.lineTo(float(width), float(height))
        clip.closeSubpath()
        painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        draw_cover(painter, image, rect)
        fade = QLinearGradient(0.0, height * 0.42, 0.0, float(height))
        fade.setColorAt(0.0, QColor(0, 0, 0, 0))
        fade.setColorAt(1.0, theme.with_alpha(theme.SURFACE, 185))
        painter.fillRect(rect, fade)
        painter.restore()

    def _paint_wrapped_description(self, painter: QPainter, rect: QRect, text: str) -> None:
        cleaned = " ".join(text.split())
        if not cleaned or rect.width() <= 0 or rect.height() <= 0:
            return
        painter.setFont(self.body_font)
        painter.setPen(QColor(MUTED))
        fm = painter.fontMetrics()
        line_h = max(16, fm.lineSpacing())
        max_lines = max(1, rect.height() // line_h)
        words = cleaned.split(" ")
        lines: list[str] = []
        current = ""
        for idx, word in enumerate(words):
            candidate = f"{current} {word}".strip() if current else word
            if fm.horizontalAdvance(candidate) <= rect.width():
                current = candidate
            else:
                if len(lines) + 1 >= max_lines:
                    remainder = f"{current} {' '.join(words[idx:])}".strip()
                    lines.append(fm.elidedText(remainder, Qt.TextElideMode.ElideRight, rect.width()))
                    current = ""
                    break
                if current:
                    lines.append(current)
                    current = word
                else:
                    lines.append(fm.elidedText(word, Qt.TextElideMode.ElideRight, rect.width()))
                    current = ""
        if current and len(lines) < max_lines:
            lines.append(fm.elidedText(current, Qt.TextElideMode.ElideRight, rect.width()))
        y = rect.top()
        for line in lines:
            painter.drawText(QRect(rect.left(), y, rect.width(), line_h), TEXT_FLAGS, line)
            y += line_h

    def paint(self, painter: QPainter, option, index) -> None:
        item = index.data(ITEM_ROLE)
        if item is None:
            return
        card_rect = QRectF(option.rect.x(), option.rect.y(),
                           float(option.rect.width()), float(self.CARD_HEIGHT)).adjusted(0, 0, -1, -1)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        opacity, dy = self.view.item_reveal_transform(option.rect)
        if opacity < 1.0:
            painter.setOpacity(opacity)
        if dy:
            painter.translate(0, dy)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_glass(self.view.viewport(), painter, radius=theme.RADIUS_CARD,
                    opacity=GLASS_OPACITY + (theme.ROW_HOVER_OPACITY if hovered else 0), bounds=card_rect)
        icon_size = 38
        image, icon_fade = self._resolve_icon(item.icon, icon_size, painter, index)
        self._paint_banner(painter, card_rect, item, index, image, icon_fade)
        pad_x = 14
        content_left = int(card_rect.left()) + pad_x
        content_right = int(card_rect.right()) - pad_x
        top_y = int(card_rect.top()) + self.BANNER_HEIGHT + 10
        icon_rect = QRect(content_left, top_y, icon_size, icon_size)
        text_left = icon_rect.right() + 10
        text_w = max(0, content_right - text_left)
        self._paint_text_line(painter, QRect(text_left, top_y, text_w, 20), item.title, self.title_font, TEXT)
        self._paint_text_line(painter, QRect(text_left, top_y + 20, text_w, 18), item.details, self.detail_font, MUTED)
        desc_top = top_y + icon_size + 8
        self._paint_icon(painter, icon_rect, image, icon_fade)
        actions = self.action_rects(option.rect, item)
        actions_top = actions[0][1].top() if actions else int(card_rect.bottom()) - 44
        desc_rect = QRect(content_left, desc_top, max(0, content_right - content_left), max(0, actions_top - desc_top - 8))
        self._paint_wrapped_description(painter, desc_rect, item.description)
        self._paint_actions(painter, actions, item)
        painter.restore()


class ContentList(QListView):
    """Native model/view scrolling; no widgets or downloads per offscreen row."""

    IMAGE_FADE_MS = 220
    item_opened = pyqtSignal(object)
    action_requested = pyqtSignal(object, str)

    def __init__(self, images: ContentImages, parent: QWidget | None = None, *, manage_images: bool = False):
        super().__init__(parent)
        self.setObjectName("contentList")
        self.setFrameShape(QListView.Shape.NoFrame)
        self.setUniformItemSizes(True)
        self.setLayoutMode(QListView.LayoutMode.Batched)
        self.setBatchSize(100)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setMouseTracking(True)
        self.viewport().setAutoFillBackground(False)
        enable_smooth_scroll(self)
        attach_top_fade(self)
        attach_bottom_fade(self)
        self.source = ContentListModel(self)
        self._pending_icon_rows: dict[str, set[QPersistentModelIndex]] = {}
        self._image_prune_timer: QTimer | None = None
        self.source.modelReset.connect(self._reset_watched_images)
        self.proxy = ContentFilterModel(self)
        self.proxy.setSourceModel(self.source)
        self.setModel(self.proxy)
        self._tile_delegate = ContentItemDelegate(self, images)
        self._card_delegate: ContentCardDelegate | None = None
        self.delegate: ContentItemDelegate = self._tile_delegate
        self._layout_mode = "tiles"
        self.setItemDelegate(self.delegate)
        self.source.action_requested.connect(self.action_requested)
        self.accent = self.window().palette().highlight().color()
        self.on_accent = self.window().palette().highlightedText().color()
        self.actions_enabled = True
        self._pressed: tuple[str, str] | None = None
        self._wave_progress = 1.0
        self._wave_origin = QPoint(0, 0)
        self._wave_anim = QVariantAnimation(self)
        self._wave_anim.setDuration(REVEAL_TOTAL_MS)
        self._wave_anim.valueChanged.connect(self._on_wave_step)
        self._image_fade_starts: dict[str, float] = {}
        self._image_fade_timer = QTimer(self)
        self._image_fade_timer.setInterval(16)
        self._image_fade_timer.timeout.connect(self._step_image_fades)
        images.ready.connect(self._image_ready)
        if manage_images:
            self._image_prune_timer = QTimer(self)
            self._image_prune_timer.setSingleShot(True)
            self._image_prune_timer.timeout.connect(self._prune_offscreen_images)
            self.verticalScrollBar().valueChanged.connect(self._queue_image_prune)

    def set_layout_mode(self, mode: str) -> None:
        mode = "cards" if mode == "cards" else "tiles"
        if mode == self._layout_mode:
            return
        self._reset_watched_images()
        if self._card_delegate is not None:
            self._card_delegate.clear_icon_backdrops()
        self._layout_mode = mode
        if mode == "cards":
            if self._card_delegate is None:
                self._card_delegate = ContentCardDelegate(self, self._tile_delegate.images)
            self.delegate = self._card_delegate
            self.setItemDelegate(self.delegate)
            self.setViewMode(QListView.ViewMode.IconMode)
            self.setFlow(QListView.Flow.LeftToRight)
            self.setMovement(QListView.Movement.Static)
            self.setWrapping(True)
            self.setResizeMode(QListView.ResizeMode.Adjust)
            self.setSpacing(0)
            self._resize_cards()
        else:
            self.delegate = self._tile_delegate
            self.setItemDelegate(self.delegate)
            self.setViewMode(QListView.ViewMode.ListMode)
            self.setFlow(QListView.Flow.TopToBottom)
            self.setWrapping(False)
            self.setResizeMode(QListView.ResizeMode.Fixed)
            self.setSpacing(0)
            self.setGridSize(QSize())
        self.doItemsLayout()
        self.viewport().update()

    def _resize_cards(self) -> None:
        if self._layout_mode != "cards":
            return
        margin = self.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, self)
        reserve = (0 if self.verticalScrollBar().isVisible()
                   else self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self))
        width = max(1, self.viewport().width() - 2 * margin - reserve)
        columns = max(1, (width + ContentCardDelegate.GAP) // 272)
        size = QSize(max(192, width // columns), ContentCardDelegate.CARD_HEIGHT + ContentCardDelegate.GAP)
        if size != self.gridSize():
            self.setGridSize(size)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._layout_mode == "cards":
            self._resize_cards()
        self._queue_image_prune()

    def updateGeometries(self) -> None:
        super().updateGeometries()
        bar = self.verticalScrollBar()
        if bar.maximum() > 0:
            bar.setMaximum(bar.maximum() + 36)

    def _on_wave_step(self, value: object) -> None:
        self._wave_progress = float(value)
        self.viewport().update()

    def reveal_wave(self, origin: QPoint | None = None) -> None:
        self._wave_anim.stop()
        if reduced_motion(self):
            self._on_wave_step(1.0)
            return
        self._wave_origin = origin if origin is not None else QPoint(0, 0)
        self._wave_progress = 0.0
        self._wave_anim.setStartValue(0.0)
        self._wave_anim.setEndValue(1.0)
        self._wave_anim.start()
        self.viewport().update()

    def item_reveal_transform(self, rect: QRect) -> tuple[float, float]:
        if self._wave_progress >= 1.0:
            return 1.0, 0.0
        vp = self.viewport()
        height = max(float(vp.height()), 1.0)
        ratio = max(0.0, min(1.0, rect.center().y() / height))
        start_t, span_t = reveal_wave_window(ratio)
        return reveal_wave_sample(self._wave_progress, start_t, span_t)

    @performance.timed("content.paint")
    def paintEvent(self, event) -> None:
        super().paintEvent(event)

    def _image_ready(self, key: str) -> None:
        rows = self._pending_icon_rows.pop(key, ())
        if self.isVisible():
            if rows and not reduced_motion(self):
                self._image_fade_starts[key] = monotonic()
                if not self._image_fade_timer.isActive():
                    self._image_fade_timer.start()
            viewport = self.viewport()
            for index in rows:
                if index.isValid():
                    rect = self.visualRect(QModelIndex(index)).intersected(viewport.rect())
                    if not rect.isEmpty():
                        viewport.update(rect.adjusted(0, -16, 0, 16))

    def _step_image_fades(self) -> None:
        if not self._image_fade_starts or not self.isVisible():
            self._image_fade_timer.stop()
            return
        now = monotonic()
        done = [key for key, start in self._image_fade_starts.items()
                if (now - start) * 1000.0 >= self.IMAGE_FADE_MS]
        for key in done:
            self._image_fade_starts.pop(key, None)
        self.viewport().update()
        if not self._image_fade_starts:
            self._image_fade_timer.stop()

    def image_opacity(self, key: str) -> float:
        start = self._image_fade_starts.get(key)
        if start is None:
            return 1.0
        elapsed = (monotonic() - start) * 1000.0
        if elapsed >= self.IMAGE_FADE_MS:
            self._image_fade_starts.pop(key, None)
            return 1.0
        return max(0.0, min(1.0, elapsed / self.IMAGE_FADE_MS))

    def watch_image(self, key: str, index: QModelIndex) -> None:
        if self.delegate.images.is_pending(key):
            self._pending_icon_rows.setdefault(key, set()).add(QPersistentModelIndex(index))

    def watch_icon(self, key: str, index: QModelIndex) -> None:
        self.watch_image(key, index)

    def _queue_image_prune(self) -> None:
        if self._image_prune_timer is not None and self._pending_icon_rows:
            self._image_prune_timer.start(0)

    def _prune_offscreen_images(self) -> None:
        viewport = self.viewport().rect().adjusted(0, -16, 0, 16)
        abandoned = []
        for key, rows in self._pending_icon_rows.items():
            rows.intersection_update(
                index for index in tuple(rows)
                if index.isValid() and viewport.intersects(self.visualRect(QModelIndex(index)))
            )
            if not rows:
                abandoned.append(key)
        for key in abandoned:
            del self._pending_icon_rows[key]
        self.delegate.images.discard(abandoned)

    def _reset_watched_images(self) -> None:
        if self._image_prune_timer is not None:
            self.delegate.images.discard(self._pending_icon_rows)
        self._pending_icon_rows.clear()

    def showEvent(self, event) -> None:
        if self._image_prune_timer is not None:
            self.delegate.images.set_visible(True)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        if self._image_prune_timer is not None:
            self._image_prune_timer.stop()
            self.delegate.images.set_visible(False)
        self._pending_icon_rows.clear()
        self._image_fade_starts.clear()
        self._image_fade_timer.stop()
        if self._card_delegate is not None:
            self._card_delegate.clear_icon_backdrops()
        self._wave_anim.stop()
        self._wave_progress = 1.0
        super().hideEvent(event)

    def set_accent(self, accent: str | QColor, foreground: str | QColor) -> None:
        self.accent, self.on_accent = QColor(accent), QColor(foreground)
        self.viewport().update()

    def set_items(self, items: list[ContentItem], *, reset_scroll: bool = False) -> None:
        selected = self.currentIndex().data(KEY_ROLE)
        offset = 0 if reset_scroll else self.verticalScrollBar().value()
        self.source.set_items(items)
        if selected:
            matches = self.proxy.match(self.proxy.index(0, 0), KEY_ROLE, selected, 1,
                                       Qt.MatchFlag.MatchExactly)
            if matches:
                self.setCurrentIndex(matches[0])
        self.verticalScrollBar().setValue(offset)

    def set_filter(self, query: str, state: str = "all") -> None:
        self.proxy.set_filter(query, state)
        self._queue_image_prune()

    def _action_at(self, point: QPoint) -> tuple[ContentItem | None, str]:
        index = self.indexAt(point)
        item = index.data(ITEM_ROLE)
        if item is None:
            return None, ""
        for action, rect in self.delegate.action_rects(self.visualRect(index), item):
            if rect.contains(point):
                return item, action.key if action.enabled and self.actions_enabled else "blocked"
        return item, "open"

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        item, action = self._action_at(event.position().toPoint())
        self._pressed = (item.key, action) if item and event.button() == Qt.MouseButton.LeftButton else None
        if action == "open":
            super().mousePressEvent(event)
        else:
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        item, action = self._action_at(event.position().toPoint())
        pressed, self._pressed = self._pressed, None
        if event.button() == Qt.MouseButton.LeftButton and item and pressed == (item.key, action):
            if action == "open":
                self.item_opened.emit(item)
            elif action != "blocked":
                self.action_requested.emit(item, action)
        if action == "open":
            super().mouseReleaseEvent(event)
        else:
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        item, action = self._action_at(event.position().toPoint())
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if item and action != "blocked"
                                  else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event) -> None:
        item = self.currentIndex().data(ITEM_ROLE)
        if item is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.item_opened.emit(item)
            event.accept()
        elif item is not None and item.checked is not None and self.actions_enabled and event.key() == Qt.Key.Key_Space:
            self.action_requested.emit(item, "toggle")
            event.accept()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        index = self.indexAt(event.pos()) if event.pos().x() >= 0 else self.currentIndex()
        item = index.data(ITEM_ROLE)
        if item is None:
            return
        menu = GlassMenu(self)
        menu.addAction(ui_icon("eye", theme.MUTED, theme.ICON_SM), "View details",
                       lambda: self.item_opened.emit(item))
        _action_icons = {
            "install": "download",
            "update": "download",
            "enable": "power",
            "disable": "power",
            "remove": "trash",
            "delete": "trash",
            "folder": "folder",
            "open_folder": "folder",
        }
        for action in item.actions:
            icon = ui_icon(_action_icons.get(action.key, "info"), theme.MUTED, theme.ICON_SM)
            entry = menu.addAction(icon, action.label, lambda checked=False, key=action.key:
                                   self.action_requested.emit(item, key))
            entry.setEnabled(action.enabled and self.actions_enabled)
        menu.exec(event.globalPos())
        menu.deleteLater()


class ProfileCardDelegate(ContentItemDelegate):
    """Paint the shared profile card, with a small cache for visible surfaces."""

    def __init__(self, view: "ProfileGrid", images: ContentImages):
        super().__init__(view, images)
        self.surfaces: OrderedDict[tuple, tuple[QPixmap, frozenset[str]]] = OrderedDict()
        self._bytes = 0

    def clear(self) -> None:
        self.surfaces.clear()
        self._bytes = 0

    def invalidate_image(self, key: str) -> bool:
        affected = [surface_key for surface_key, (_, sources) in self.surfaces.items() if key in sources]
        for surface_key in affected:
            pixmap, _ = self.surfaces.pop(surface_key)
            self._bytes -= pixmap.width() * pixmap.height() * 4
        return bool(affected)

    def sizeHint(self, option, index) -> QSize:
        return QSize(max(160, self.view.gridSize().width() - 12), 170)

    def action_rects(self, rect, item):
        return [(ContentAction("menu", "Profile actions"), QRect(rect.right() - 41, rect.top() + 10, 30, 30))]

    def paint(self, painter, option, index) -> None:
        item = index.data(ITEM_ROLE)
        if item is None:
            return
        profile = item.payload
        w, h = option.rect.width(), option.rect.height()
        scale = painter.device().devicePixelRatioF()
        artwork, icon = str(profile.artwork), str(profile.icon)
        key = (item.key, artwork, icon, w, h, scale, theme.CORNER_SCALE)
        cached = self.surfaces.get(key)
        if cached is None:
            surface = compose_profile_surface(artwork, icon, w, h, scale, self.images)
            self.surfaces[key] = surface, profile_surface_image_keys(self.images, artwork, icon)
            self._bytes += surface.width() * surface.height() * 4
            while self._bytes > 4 * 1024 * 1024 or len(self.surfaces) > 24:
                _, (old, _) = self.surfaces.popitem(last=False)
                self._bytes -= old.width() * old.height() * 4
        else:
            surface, _ = cached
            self.surfaces.move_to_end(key)
        painter.save()
        opacity, dy = self.view.item_reveal_transform(option.rect)
        if opacity < 1.0:
            painter.setOpacity(opacity)
        if dy:
            painter.translate(0, dy)
        painter.translate(option.rect.topLeft())
        painter.drawPixmap(0, 0, surface)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_profile_caption(painter, item.title, item.details, w, h, self.view.accent.name(),
                              selected=item.key == self.view.selected_id, has_actions=True,
                              highlighted=bool(option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus)))
        painter.setPen(QColor(theme.TEXT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.with_alpha(theme.SURFACE, 170))
        action_rect = QRectF(w - 42, 10, 30, 30)
        action_radius = float(theme.scaled_radius(theme.RADIUS_FIELD))
        painter.drawRoundedRect(action_rect, action_radius, action_radius)
        paint_glass_border(painter, action_rect, action_radius)
        paint_profile_actions(painter, QPoint(w - 27, 25))
        painter.restore()


class ProfileGrid(ContentList):
    """Library grid using the existing stable content model and interactions."""

    def __init__(self, images: ContentImages, parent: QWidget | None = None):
        super().__init__(images, parent)
        self.selected_id: str | None = None
        previous = self.delegate
        self.delegate = ProfileCardDelegate(self, images)
        self.setItemDelegate(self.delegate)
        previous.deleteLater()
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setMovement(QListView.Movement.Static)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self._resize_grid()
        self.action_requested.connect(self._profile_action)

    def _resize_grid(self) -> None:
        margin = self.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, self)
        reserve = (0 if self.verticalScrollBar().isVisible()
                   else self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self))
        # Icon-mode layout reserves the native scrollbar extent before deciding
        # whether a scrollbar is needed, even when the styled bar is narrower.
        width = max(1, self.viewport().width() - 2 * margin - reserve)
        columns = max(1, (width + 12) // 312)
        size = QSize(max(172, width // columns), 182)
        if size != self.gridSize():
            self.setGridSize(size)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_grid()

    def _image_ready(self, key: str) -> None:
        if self.delegate.invalidate_image(key) and self.isVisible():
            self.viewport().update()

    def hideEvent(self, event) -> None:
        self.delegate.clear()
        super().hideEvent(event)

    def _profile_action(self, item: ContentItem, action: str) -> None:
        if action == "menu":
            index = self.currentIndex()
            matches = self.proxy.match(self.proxy.index(0, 0), KEY_ROLE, item.key, 1, Qt.MatchFlag.MatchExactly)
            if matches:
                index = matches[0]
            self._show_actions(item, self.viewport().mapToGlobal(self.visualRect(index).topRight() + QPoint(-10, 40)))

    def _show_actions(self, item: ContentItem, position: QPoint) -> None:
        menu = build_profile_actions_menu(
            self,
            installed=bool(item.payload.installed),
            include_open_home=True,
            on_action=lambda action: self.action_requested.emit(item, action),
        )
        menu.popup(position)

    def contextMenuEvent(self, event) -> None:
        index = self.indexAt(event.pos()) if event.pos().x() >= 0 else self.currentIndex()
        item = index.data(ITEM_ROLE)
        if item is not None:
            self._show_actions(item, event.globalPos())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            item = self.currentIndex().data(ITEM_ROLE)
            if item is not None:
                self.item_opened.emit(item)
            event.accept()
        else:
            super().keyPressEvent(event)


class _PageArrowButton(QPushButton):
    def __init__(self, direction: int, parent: QWidget | None = None):
        super().__init__(parent)
        self._direction = direction
        self.setObjectName("quiet")
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(TEXT if self.isEnabled() else theme.DISABLED_TEXT)
        painter.setPen(QPen(color, 1.7, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        cx, cy = self.width() / 2, self.height() / 2
        chevron = QPainterPath()
        chevron.moveTo(cx - self._direction * 2.5, cy - 4.5)
        chevron.lineTo(cx + self._direction * 2.5, cy)
        chevron.lineTo(cx - self._direction * 2.5, cy + 4.5)
        painter.drawPath(chevron)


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
        self._phase = (self._phase + 1) % 20
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _paint_card_skeletons(self, painter: QPainter, w: int, base_alpha: int, muted_alpha: int) -> None:
        gap = ContentCardDelegate.GAP
        card_h = ContentCardDelegate.CARD_HEIGHT
        banner_h = ContentCardDelegate.BANNER_HEIGHT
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
        row_h = ContentItemDelegate.HEIGHT
        count = min(self._rows, ceil(self.height() / row_h))
        for i in range(count):
            y = i * row_h
            row = QRect(0, y, w, row_h)
            paint_glass(self, painter, radius=theme.RADIUS_CARD, bounds=ContentItemDelegate.surface_rect(row))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, base_alpha))
            icon = ContentItemDelegate.icon_rect(row)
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


class ContentPagination(QWidget):
    requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(theme.RESULT_STATUS_HEIGHT)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.previous = _PageArrowButton(-1)
        self.previous.setAccessibleName("Previous page")
        self.previous.setToolTip("Previous page")
        self.previous.clicked.connect(lambda: self.requested.emit(-1))
        self.label = text_label("", theme.FONT_DETAIL, muted=True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setMinimumWidth(64)
        self.next = _PageArrowButton(1)
        self.next.setAccessibleName("Next page")
        self.next.setToolTip("Next page")
        self.next.clicked.connect(lambda: self.requested.emit(1))
        for widget in (self.previous, self.label, self.next):
            layout.addWidget(widget)

    def display(self, offset: int, total: int, page_size: int = 20, *, busy: bool = False) -> None:
        self.setVisible(total > page_size)
        self.previous.setEnabled(offset > 0 and not busy)
        self.next.setEnabled(offset + page_size < total and not busy)
        self.label.setText(f"{offset // page_size + 1} / {max(1, (total + page_size - 1) // page_size)}")


class ContentImage(QWidget):
    def __init__(self, images: ContentImages, source: str | bytes | None = None,
                 parent: QWidget | None = None, *, limit: int = 128):
        super().__init__(parent)
        self.images, self.source, self.limit = images, source, limit
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        images.ready.connect(self._ready)

    def _ready(self, key: str) -> None:
        if self.isVisible() and self.source and key == self.images.key(self.source, self.limit):
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        image = self.images.get(self.source, self.limit)
        if image is None:
            image = self.images.fallback
        if not image.isNull():
            size = image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(QPoint(0, 0), size)
            target.moveCenter(self.rect().center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, image)


class ContentMarkdown(QTextBrowser):
    """Qt Markdown with asynchronous images and explicit HTTP(S) links."""

    link_requested = pyqtSignal(str)

    def __init__(self, images: ContentImages | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("contentMarkdown")
        self.setFrameShape(QTextBrowser.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.viewport().setAutoFillBackground(False)
        enable_smooth_scroll(self)
        attach_top_fade(self)
        attach_bottom_fade(self)
        self.images = images
        self._accent: QColor | None = None
        self._resources: dict[str, QUrl] = {}
        self.anchorClicked.connect(lambda url: self.link_requested.emit(url.toString()))
        if images is not None:
            images.ready.connect(self._image_ready)
        self.document().setDefaultFont(ui_font(theme.FONT_LABEL))

    def display(self, value: str, base_url: str = "https://modrinth.com/") -> None:
        self._resources.clear()
        self.document().setBaseUrl(QUrl(base_url))
        self.document().setMarkdown(normalize_mod_markdown(value, base_url),
                                    QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
        self._style_links()
        self.verticalScrollBar().setValue(0)

    def set_accent(self, accent: str | QColor) -> None:
        self._accent = QColor(accent)
        self._style_links()

    def _style_links(self) -> None:
        if self._accent is None:
            return
        spans = []
        block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid() and fragment.charFormat().isAnchor():
                    spans.append((fragment.position(), fragment.length()))
                iterator += 1
            block = block.next()
        formatting = QTextCharFormat()
        formatting.setForeground(self._accent)
        cursor = QTextCursor(self.document())
        for start, length in spans:
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(formatting)

    def loadResource(self, kind: int, url: QUrl):
        resolved = self.document().baseUrl().resolved(url)
        if self.images is None or kind != QTextDocument.ResourceType.ImageResource or resolved.scheme() not in {"http", "https"}:
            return None
        source = resolved.toString()
        key = self.images.key(source, 768)
        self._resources[key] = url
        image = self.images.get(source, 768)
        if image is not None:
            return image.toImage()
        placeholder = QImage(1, 1, QImage.Format.Format_RGBA8888)
        placeholder.fill(Qt.GlobalColor.transparent)
        return placeholder

    def _image_ready(self, key: str) -> None:
        if self.images is None:
            return
        url = self._resources.get(key)
        if url is not None and self.isVisible():
            source = self.document().baseUrl().resolved(url).toString()
            image = self.images.get(source, 768)
            if image is not None:
                self.document().addResource(QTextDocument.ResourceType.ImageResource, url, image.toImage())
                self.document().markContentsDirty(0, self.document().characterCount())
                self.viewport().update()
