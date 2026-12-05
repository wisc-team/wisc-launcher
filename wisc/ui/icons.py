"""Shared modern SVG icon registry and theme-adaptive button icon helpers."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QByteArray, QEvent, QObject, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget

from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme as theme

_ICON_PROP = "_wisc_icon_spec"


class _IconThemeWatcher(QObject):
    """Re-tints a button's bound icon when shown or when its palette changes."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(watched, QAbstractButton) and event.type() in (
            QEvent.Type.Show,
            QEvent.Type.PaletteChange,
            QEvent.Type.DynamicPropertyChange,
        ):
            _apply_bound_icon(watched, _active_colors(watched))
        return False


_WATCHER: _IconThemeWatcher | None = None


def _watcher() -> _IconThemeWatcher:
    global _WATCHER
    if _WATCHER is None:
        _WATCHER = _IconThemeWatcher(QApplication.instance())
    return _WATCHER


def _active_colors(widget: QWidget, explicit: dict[str, str] | None = None) -> dict[str, str]:
    if explicit:
        return explicit
    stored = widget.property("_wisc_icon_colors")
    if isinstance(stored, dict) and stored:
        return stored
    win = widget.window() if widget is not None else None
    win_colors = getattr(win, "_colors", None)
    if isinstance(win_colors, dict) and win_colors:
        return win_colors
    return theme.get_theme(theme.DEFAULT_THEME)


@lru_cache(maxsize=64)
def resolve_icon_path(name: str) -> Path | None:
    """Resolve an icon name to a bundled SVG under .assets/."""
    for folder in ("icons/ui", "settings", "tab-icons"):
        candidate = ASSETS_DIR / folder / f"{name}.svg"
        if candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=256)
def _render_svg_pixmap(path_str: str, color_hex: str, size: int, dpr: float, pad_right: int = 0) -> QPixmap:
    path = Path(path_str)
    if not path.is_file():
        return QPixmap()
    raw = path.read_text(encoding="utf-8")
    for token in ("#FFFFFF", "#ffffff", "#46BA34"):
        raw = raw.replace(token, color_hex)
    renderer = QSvgRenderer(QByteArray(raw.encode("utf-8")))
    if not renderer.isValid():
        return QPixmap()
    w = size + max(0, pad_right)
    px_w = max(1, int(round(w * dpr)))
    px_h = max(1, int(round(size * dpr)))
    pm = QPixmap(px_w, px_h)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
    painter.end()
    return pm


def ui_pixmap(name: str, color: str = theme.TEXT, size: int = theme.ICON_BTN, *, pad_right: int = 0) -> QPixmap:
    """Render a named SVG icon into a crisp DPR-aware QPixmap tinted with `color`."""
    path = resolve_icon_path(name)
    if path is None:
        return QPixmap()
    app = QApplication.instance()
    dpr = max(1.0, float(app.devicePixelRatio())) if app is not None else 1.0
    parsed = QColor(color)
    color_hex = parsed.name() if parsed.isValid() else theme.TEXT
    return _render_svg_pixmap(str(path), color_hex, size, dpr, pad_right)


def ui_icon(name: str, color: str = theme.TEXT, size: int = theme.ICON_BTN, *, pad_right: int = 0) -> QIcon:
    """Return a crisp DPR-aware QIcon tinted with `color`."""
    pm = ui_pixmap(name, color, size, pad_right=pad_right)
    return QIcon(pm) if not pm.isNull() else QIcon()


def _resolve_button_color(button: QAbstractButton, role: str, colors: dict[str, str]) -> str:
    if role == "muted":
        return theme.MUTED
    if role == "accent":
        return colors.get("btn_primary", theme.DEFAULT_ACCENT)
    if button.objectName() == "tab":
        if not button.isChecked():
            return theme.MUTED
        return colors.get("btn_primary_text", theme.TEXT) if button.property("sliding") else theme.TEXT
    if role == "primary" or bool(button.property("primary")) or (button.isCheckable() and button.isChecked()):
        return colors.get("btn_primary_text", theme.TEXT)
    return theme.TEXT


def _apply_bound_icon(button: QAbstractButton, colors: dict[str, str] | None = None) -> None:
    spec = button.property(_ICON_PROP)
    if not isinstance(spec, tuple) or len(spec) != 3:
        return
    name, size, role = spec
    resolved = _active_colors(button, colors)
    color = _resolve_button_color(button, role, resolved)
    pad = 4 if button.text() else 0
    button.setIcon(ui_icon(name, color, size, pad_right=pad))
    button.setIconSize(QSize(size + pad, size))


def bind_button_icon(
    button: QAbstractButton,
    name: str,
    *,
    size: int = theme.ICON_BTN,
    role: str = "auto",
    colors: dict[str, str] | None = None,
) -> None:
    """Attach a theme-adaptive SVG icon to a button, updating on show, toggle, and theme changes."""
    first_bind = button.property(_ICON_PROP) is None
    button.setProperty(_ICON_PROP, (name, size, role))
    if colors is not None:
        button.setProperty("_wisc_icon_colors", dict(colors))
    if first_bind:
        button.installEventFilter(_watcher())
        if button.isCheckable():
            button.toggled.connect(
                lambda _checked, btn=button: _apply_bound_icon(btn)
            )
    _apply_bound_icon(button, colors)


def refresh_themed_icons(root: QWidget, colors: dict[str, str]) -> None:
    """Re-tint all bound button icons under `root` for the active theme palette."""
    palette = dict(colors)
    for button in root.findChildren(QAbstractButton):
        if button.property(_ICON_PROP) is not None:
            button.setProperty("_wisc_icon_colors", palette)
            _apply_bound_icon(button, palette)


def empty_state_icon(name: str, color: str = theme.MUTED, size: int = theme.ICON_XL) -> QLabel:
    """Centered vector icon label for empty states and cards."""
    label = QLabel()
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setPixmap(ui_pixmap(name, color, size))
    label.setFixedHeight(size + 6)
    return label
