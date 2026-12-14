"""Compact Wisc wardrobe: model buttons and one trailing add tile."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QLayout, QVBoxLayout, QWidget

from wisc.core.storage import get_active_account
from wisc.services import wardrobe
from wisc.ui import theme
from wisc.ui.components import (
    ElidedLabel, GlassButton, GlassMenu, GlassPanel, HorizontalDivider, LauncherComboBox,
    paint_accent_card, paint_inset_glass, text_label,
)
from wisc.ui.icons import bind_button_icon
from wisc.ui.wisc_account import _WiscDialog, _button, _field


def require_account(expected: dict) -> None:
    active = get_active_account()
    if active.get("id") != expected.get("id") or active.get("type") != "wisc":
        raise ValueError("Your account changed. Open Skins again.")


class SkinSaveDialog(_WiscDialog):
    def __init__(self, runner, account: dict, parent: QWidget, *, path: Path | None = None,
                 row: dict | None = None, deleting: bool = False, kind: str = "skin"):
        title = f"Delete {kind}?" if deleting else f"Replace {kind}" if path and row else f"Add {kind}" if path else f"Rename {kind}"
        super().__init__(runner, title, 380, parent)
        self._account, self._path, self._row, self._deleting = dict(account), path, row, deleting
        self._kind = kind
        self._validated = path is None
        self._preview = QLabel()
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setVisible(path is not None and not deleting)
        self._body.addWidget(self._preview)
        self._name = _field(f"{kind.capitalize()} name")
        self._name.setMaxLength(32)
        self._name.setText(str(row.get("name", "Skin")) if row else (path.stem[:32] if path else "Skin"))
        self._body.addWidget(self._name)
        self._model = LauncherComboBox(height=theme.FIELD_HEIGHT)
        self._model.setAccessibleName("Skin arm model")
        self._model.addItem("Classic", "classic")
        self._model.addItem("Slim", "slim")
        self._model.setCurrentIndex(1 if (row or account).get("model", account.get("skin_model")) == "slim" else 0)
        self._model.setVisible(kind == "skin" and path is not None and not deleting)
        self._body.addWidget(self._model)
        if deleting:
            self._name.setReadOnly(True)
            prompt = f"This removes the saved {kind} from your cloud wardrobe."
            if row and row.get("active"):
                prompt += " Your account will use the default skin." if kind == "skin" else " Your cape will be removed."
            label = text_label(prompt, theme.FONT_BODY, muted=True)
            label.setWordWrap(True)
            self._body.addWidget(label)
        self._body.addWidget(self._status)
        actions = QHBoxLayout()
        self._cancel = _button("Cancel")
        self._cancel.clicked.connect(self.reject)
        actions.addWidget(self._cancel)
        actions.addStretch(1)
        self._save_use = _button("Save && use")
        self._save_use.setVisible(path is not None and row is None)
        self._save_use.clicked.connect(lambda: self._save(True))
        actions.addWidget(self._save_use)
        self._save_button = _button("Delete" if deleting else "Save", primary=True)
        self._save_button.clicked.connect(lambda: self._save(False))
        actions.addWidget(self._save_button)
        self.footer.addLayout(actions)
        self._name.textChanged.connect(self._sync_controls)
        self._model.currentIndexChanged.connect(self._load_preview)
        self._sync_controls()
        if path is not None and not deleting:
            self._load_preview()

    def _load_preview(self, _index: int = 0) -> None:
        if self._busy or self._path is None:
            return
        self._validated = False
        model = self._model.currentData()

        def prepare():
            from wisc.services.skins import SkinRenderer, ensure_64x64, read_wisc_texture
            _, image = read_wisc_texture(self._kind, self._path)
            if self._kind == "cape":
                return wardrobe.cape_thumbnail(image)
            return SkinRenderer(ensure_64x64(image), model, "standing").render_bytes(width=120, height=160, scale=3.8)

        def ready(data: bytes):
            pixmap = QPixmap()
            pixmap.loadFromData(data)
            self._preview.setPixmap(pixmap)
            self._validated = True
            self._sync_controls()

        self._run(prepare, "Loading preview…", ready)

    def _show_error(self, error: Exception) -> None:
        if isinstance(error, (ValueError, OSError)):
            self._set_status(str(error))
        else:
            super()._show_error(error)

    def _sync_controls(self) -> None:
        enabled = not self._busy and self._validated and bool(self._name.text().strip())
        self._save_button.setEnabled(enabled)
        self._save_use.setEnabled(enabled)
        self._cancel.setEnabled(not self._busy)
        self._name.setEnabled(not self._busy)
        self._model.setEnabled(not self._busy)

    def _save(self, activate: bool) -> None:
        name, model = self._name.text().strip(), self._model.currentData()

        def operation():
            require_account(self._account)
            account_id = self._account["id"]
            if self._deleting:
                wardrobe.delete_skin(account_id, self._row["id"])
            elif self._path:
                wardrobe.save_texture(account_id, self._path, name, model, kind=self._kind, activate=activate,
                                      replace_id=self._row["id"] if self._row else None)
            else:
                wardrobe.rename_skin(account_id, self._row["id"], name)

        self._run(operation, "Saving…", lambda _: self.accept())


class _SkinCard(GlassPanel):
    def paint_surface(self, painter) -> None:
        paint_inset_glass(self, painter, radius=theme.RADIUS_CARD, border=True)


class _ModelButton(GlassButton):
    """Highlight the equipped model while keeping its card footer neutral."""

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if self.property("equipped"):
            paint_accent_card(
                self,
                painter,
                QRectF(self.rect()),
                radius=theme.RADIUS_BUTTON,
                accent=QColor(self.property("accent")),
                border=True,
            )
        hp = 1.0 if (self.hasFocus() or self.isDown()) else self._hover_progress
        if hp > 0.005:
            paint_inset_glass(self, painter, radius=theme.RADIUS_BUTTON,
                             opacity=theme.GLASS_HOVER_OPACITY * hp, border=False)
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        pixmap = self.icon().pixmap(self.iconSize(), mode)
        size = pixmap.deviceIndependentSize()
        painter.drawPixmap(round((self.width() - size.width()) / 2),
                           round((self.height() - size.height()) / 2), pixmap)


class WardrobePanel(QWidget):
    equip_requested = pyqtSignal(str)
    add_requested = pyqtSignal()
    manage_requested = pyqtSignal(str, str)
    CARD_WIDTH = 136
    CARD_HEIGHT = 198
    MIN_CARD_WIDTH = 112

    def __init__(self, parent: QWidget | None = None, *, kind: str = "skin"):
        super().__init__(parent)
        self.kind = kind
        self._entries: list[dict] = []
        self._active = None
        self._busy = False
        self._colors = theme.get_theme(theme.DEFAULT_THEME)
        self._columns = 0
        self._tiles: list[QWidget] = []
        self._buttons: list[GlassButton] = []
        self._entry_widgets: list[tuple[dict, QWidget, GlassButton]] = []
        self._signature = None
        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        self._header = header
        header.addWidget(text_label("Skins" if kind == "skin" else "Capes", theme.FONT_SECTION_HEADING, bold=True))
        header.addWidget(HorizontalDivider(), 1)
        self.count = text_label("0 / 10", theme.FONT_DETAIL, muted=True)
        self.count.setToolTip(f"Cloud {kind}s · up to 10 saved {kind}s")
        header.addWidget(self.count)
        layout.addLayout(header)
        self._grid = QGridLayout()
        self._grid.setSpacing(theme.TOOLBAR_GAP)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addLayout(self._grid)

    def set_entries(self, entries: list[dict], active: str | None, colors: dict) -> None:
        entries_signature = ([(row.get("id"), row.get("name"), row.get("model"), row.get("thumbnail"))
                              for row in entries], dict(colors))
        signature = (entries_signature, active)
        if signature == self._signature:
            return
        if self._signature is not None and self._signature[0] == entries_signature:
            self._signature = signature
            self._entries, self._active, self._colors = entries, active, colors
            for row, tile, button in self._entry_widgets:
                selected = row["id"] == active
                tile.setProperty("equipped", selected)
                button.setProperty("equipped", selected)
                name = str(row.get("name") or "Skin")
                button.setToolTip(
                    name + (f" · {str(row.get('model', 'classic')).capitalize()}" if self.kind == "skin" else "")
                    + (" · Equipped" if selected else " · Click to equip")
                )
                tile.update()
                button.update()
            return
        self._signature = signature
        self._entries, self._active, self._colors = entries, active, colors
        self.count.setText(f"{len(entries)} / {wardrobe.SKIN_LIMIT}")
        self.count.setToolTip(f"All 10 {self.kind} slots are full · replace or delete one" if len(entries) >= 10
                              else f"Cloud {self.kind}s · up to 10 saved {self.kind}s")
        while self._grid.count():
            item = self._grid.takeAt(0)
            item.widget().hide()
            item.widget().deleteLater()
        self._tiles.clear()
        self._buttons.clear()
        self._entry_widgets.clear()
        for row in entries:
            tile = _SkinCard(radius=theme.RADIUS_CARD)
            selected = row["id"] == active
            tile.setProperty("equipped", selected)
            tile.setProperty("accent", colors["btn_primary"])
            tile.setFixedHeight(self.CARD_HEIGHT)
            column = QVBoxLayout(tile)
            column.setContentsMargins(8, 8, 8, 8)
            column.setSpacing(6)
            button = _ModelButton(border=False)
            button.setProperty("equipped", selected)
            button.setProperty("accent", colors["btn_primary"])
            button.setFixedHeight(146)
            button.setMinimumWidth(0)
            name = str(row.get("name") or "Skin")
            button.setAccessibleName(f"Equip {name}")
            button.setToolTip(name + (f" · {str(row.get('model', 'classic')).capitalize()}" if self.kind == "skin" else "")
                              + (" · Equipped" if row["id"] == active else " · Click to equip"))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            pixmap = QPixmap()
            if pixmap.loadFromData(row.get("thumbnail", b"")):
                button.setIcon(QIcon(pixmap))
                button.setIconSize(QSize(106, 140))
            else:
                bind_button_icon(button, "image", size=36)
            button.clicked.connect(lambda checked=False, key=row["id"]: self.equip_requested.emit(key))
            column.addWidget(button)
            footer = QHBoxLayout()
            label = ElidedLabel(name)
            label.setFont(theme.ui_font(theme.FONT_SMALL))
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet(f"color: {theme.TEXT}; background: transparent;")
            label.setToolTip(name)
            footer.addWidget(label, 1)
            more = _ModelButton(border=False)
            bind_button_icon(more, "more-horizontal", size=18,
                             colors=colors)
            more.setFixedSize(28, 28)
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setAccessibleName(f"Manage {name}")
            more.setToolTip(f"Manage {self.kind}")
            more.clicked.connect(lambda checked=False, key=row["id"], control=more: self._menu(key, control))
            footer.addWidget(more)
            column.addLayout(footer)
            self._buttons.extend((button, more))
            self._tiles.append(tile)
            self._entry_widgets.append((row, tile, button))
        # Exactly one empty tile, and none when all ten cloud slots are occupied.
        if len(entries) < wardrobe.SKIN_LIMIT:
            tile = _SkinCard(radius=theme.RADIUS_CARD, border=False)
            tile.setFixedHeight(self.CARD_HEIGHT)
            column = QVBoxLayout(tile)
            column.setContentsMargins(8, 8, 8, 8)
            column.setSpacing(6)
            add = _ModelButton(border=False)
            add.setFixedHeight(146)
            add.setMinimumWidth(0)
            bind_button_icon(add, "plus", size=28)
            add.setAccessibleName(f"Add {self.kind}")
            add.setToolTip(f"Add a {self.kind} to your cloud wardrobe")
            add.setCursor(Qt.CursorShape.PointingHandCursor)
            add.clicked.connect(self.add_requested.emit)
            column.addWidget(add)
            label = text_label(f"Add {self.kind}", theme.FONT_SMALL, muted=True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedHeight(28)
            column.addWidget(label)
            self._tiles.append(tile)
            self._buttons.append(add)
        self._relayout(force=True)
        self.set_busy(self._busy)

    def _menu(self, texture_id: str, button: GlassButton) -> None:
        menu = GlassMenu(button)
        for title, action in (("Rename", "rename"), ("Replace PNG", "replace"), ("Delete", "delete")):
            item = menu.addAction(title)
            item.triggered.connect(lambda checked=False, verb=action: self.manage_requested.emit(texture_id, verb))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(button.mapToGlobal(button.rect().bottomLeft()))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in self._buttons:
            button.setEnabled(not busy)

    def _relayout(self, *, force: bool = False) -> None:
        gap = self._grid.spacing()
        columns = max(1, min(6, (self.width() + gap) // (self.MIN_CARD_WIDTH + gap)))
        card_width = max(1, (self.width() - (columns - 1) * gap) // columns)
        geometry = (columns, card_width)
        if geometry == getattr(self, "_grid_geometry", None) and not force:
            return
        self._grid_geometry = geometry
        self._columns = columns
        while self._grid.count():
            self._grid.takeAt(0)
        for row in range(self._grid.rowCount()):
            self._grid.setRowMinimumHeight(row, 0)
        for index, tile in enumerate(self._tiles):
            tile.setFixedWidth(card_width)
            self._grid.addWidget(tile, index // columns, index % columns, Qt.AlignmentFlag.AlignTop)
            self._grid.setRowMinimumHeight(index // columns, self.CARD_HEIGHT)
        rows = (len(self._tiles) + columns - 1) // columns
        height = self._header.sizeHint().height() + self.layout().spacing()
        height += rows * self.CARD_HEIGHT + max(0, rows - 1) * gap
        self.setMinimumHeight(height)
        self.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def minimumSizeHint(self) -> QSize:
        # Let the parent narrow the grid before deciding how many rows it needs.
        return QSize(self.MIN_CARD_WIDTH, self.minimumHeight())

    def sizeHint(self) -> QSize:
        return QSize(self.CARD_WIDTH * 3 + self._grid.spacing() * 2, self.minimumHeight())
