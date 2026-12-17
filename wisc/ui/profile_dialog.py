"""In-app profile creation and editing page, plus profile action menus and delete confirmation."""

from __future__ import annotations

from pathlib import Path
import re
import uuid

from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from wisc.core.paths import ASSETS_DIR
from wisc.mods.compatibility import fabric_loader_satisfies
from wisc.services import artwork as artwork_service
from wisc.services import banners as banner_service
from wisc.services import client, launcher
from wisc.services import profiles as profile_service
from wisc.ui import theme as theme
from wisc.ui.account_welcome import ProviderBadge
from wisc.ui.components import (
    GlassButton, GlassLineEdit, GlassPanel, IconTile, LauncherComboBox, PageHeader,
    ProfileCard, enable_smooth_scroll, resolve_profile_icon_path, text_label,
)
from wisc.ui.components import build_profile_actions_menu as build_profile_actions_menu
from wisc.ui.icons import bind_button_icon, empty_state_icon, ui_pixmap
from wisc.ui.dialogs import LauncherDialog
from wisc.ui.options import GlassSwitch
from wisc.ui.tasks import LatestServiceTask, ServiceRunner

LOADERS = ("Vanilla", "Fabric", "Forge", "Quilt", "NeoForge")


class NewInstanceDialog(LauncherDialog):
    """Choose a creation path before loading a catalog or opening an editor."""

    def __init__(self, parent: QWidget, colors: dict[str, str]):
        super().__init__("New instance", parent, width=576)
        self._colors = colors
        self.source = ""
        self._header = QWidget()
        header = QHBoxLayout(self._header)
        header.setContentsMargins(0, 0, 0, 0)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        heading.addWidget(self.title_label)
        heading.addWidget(text_label("How would you like to start?", theme.FONT_BODY, muted=True))
        header.addLayout(heading, 1)
        close = GlassButton()
        close.setFixedSize(theme.COMPACT_HEIGHT, theme.COMPACT_HEIGHT)
        close.setAccessibleName("Close")
        bind_button_icon(close, "close", role="muted")
        close.clicked.connect(self.reject)
        header.addWidget(close)
        self.panel.layout().insertWidget(0, self._header)

        self.body.setSpacing(theme.CONTENT_ROW_GAP)
        self._choices: dict[str, GlassButton] = {}
        self._choice_tiles: dict[str, tuple[str, IconTile]] = {}
        self._choice_arrows: dict[str, QLabel] = {}
        for source, icon, title, detail in (
            ("wisc", "account-wisc", "Wisc Client", "Play on Fabric with the Wisc HUD, zoom and other tools."),
            ("custom", "sliders", "Custom", "Choose a Minecraft version and loader, then add your own mods."),
            ("browse", "package", "Browse modpacks", "Find a ready-made pack on Modrinth or CurseForge."),
            ("import", "file-plus", "Import a pack file", "Open a .mrpack, CurseForge ZIP or local pack.toml file."),
            ("packwiz", "material-link", "Install from packwiz", "Use a hosted pack.toml URL or choose a local pack.toml file."),
        ):
            button = GlassButton(radius=theme.RADIUS_CARD)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(title)
            button.setAccessibleDescription(detail)
            button.setMinimumHeight(68)
            row = QHBoxLayout(button)
            row.setContentsMargins(16, 12, 16, 12)
            row.setSpacing(14)
            if source == "wisc":
                row.addWidget(ProviderBadge("wisc", 42))
            else:
                tile = IconTile(icon)
                row.addWidget(tile)
                self._choice_tiles[source] = (icon, tile)
            labels = QVBoxLayout()
            labels.setSpacing(3)
            title_row = QHBoxLayout()
            title_row.setSpacing(8)
            title_row.addWidget(text_label(title, theme.FONT_ROW_TITLE, bold=True))
            title_row.addStretch(1)
            labels.addLayout(title_row)
            description = text_label(detail, theme.FONT_DETAIL, muted=True)
            description.setFont(theme.ui_font(theme.FONT_DETAIL, family=theme.WINDOWS_FONT_FAMILY))
            description.setWordWrap(True)
            labels.addWidget(description)
            row.addLayout(labels, 1)
            arrow = empty_state_icon("arrow-right", size=theme.ICON_BTN)
            row.addWidget(arrow)
            self._choice_arrows[source] = arrow
            button.clicked.connect(lambda checked=False, key=source: self._select(key))
            self.body.addWidget(button)
            self._choices[source] = button
            button.toggled.connect(self._refresh_choice_appearance)
        self._choices["wisc"].setChecked(True)
        self._choices["wisc"].setFocus()

        self.footer.addStretch(1)
        cancel = GlassButton("Cancel")
        cancel.setFixedHeight(theme.BUTTON_HEIGHT)
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        next_button = GlassButton("Next", accented=True)
        next_button.setFixedHeight(theme.BUTTON_HEIGHT)
        bind_button_icon(next_button, "arrow-right", size=theme.ICON_BTN)
        next_button.clicked.connect(lambda: self._choose(self._selected_source))
        self.footer.addWidget(next_button)
        self._selected_source = "wisc"

    def _refresh_choice_appearance(self) -> None:
        for source, button in self._choices.items():
            checked = button.isChecked()
            foreground = self._colors["btn_primary_text"]
            for label in button.findChildren(QLabel):
                label.setStyleSheet(f"color: {foreground};" if checked else "")
            if source in self._choice_tiles:
                icon, tile = self._choice_tiles[source]
                tile.set_icon(icon, color=foreground if checked else theme.MUTED)
            self._choice_arrows[source].setPixmap(ui_pixmap(
                "arrow-right", foreground if checked else theme.MUTED, theme.ICON_BTN,
            ))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "_choice_arrows"):
            palette = self.palette()
            self._colors = {
                **self._colors,
                "btn_primary": palette.highlight().color().name(),
                "btn_primary_text": palette.highlightedText().color().name(),
            }
            self._refresh_choice_appearance()

    def _choose(self, source: str) -> None:
        self.source = source
        self.accept()

    def _select(self, source: str) -> None:
        self._selected_source = source
        for key, button in self._choices.items():
            button.setChecked(key == source)


def choose_pack_file(parent: QWidget) -> Path | None:
    file, _ = QFileDialog.getOpenFileName(parent, "Import Minecraft modpack", "", "Modpacks (*.mrpack *.zip *.toml)")
    return Path(file) if file else None


class PackwizDialog(LauncherDialog):
    def __init__(self, parent: QWidget):
        super().__init__("Install from packwiz", parent, width=504)
        self.source: Path | str | None = None
        self.body.addWidget(text_label("Enter a pack.toml URL from a source you trust.", theme.FONT_BODY))
        self.url = GlassLineEdit()
        self.url.setAccessibleName("Packwiz URL")
        self.url.setPlaceholderText("https://example.com/pack.toml")
        self.url.setFixedHeight(theme.FIELD_HEIGHT)
        self.body.addWidget(self.url)
        self.url.returnPressed.connect(self._use_url)
        self.url.setFocus()
        self.error = text_label("Enter an HTTPS address for the pack manifest.", theme.FONT_DETAIL)
        self.error.hide()
        self.body.addWidget(self.error)
        local = GlassButton("Choose local file")
        bind_button_icon(local, "folder")
        local.clicked.connect(self._browse)
        self.footer.addWidget(local)
        self.footer.addStretch()
        cancel = GlassButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        review = GlassButton("Review pack", accented=True)
        review.clicked.connect(self._use_url)
        self.footer.addWidget(review)
        for button in (local, cancel, review):
            button.setFixedHeight(theme.BUTTON_HEIGHT)

    def _use_url(self) -> None:
        value = self.url.text().strip()
        if not value.lower().startswith("https://"):
            self.error.show()
            return
        self.source = value
        self.accept()

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose pack.toml", "", "Packwiz manifest (*.toml)")
        if path:
            self.source = Path(path)
            self.accept()


def bundled_profile_icons() -> list[tuple[str, Path]]:
    """Return available bundled block and mob face profile icons."""
    icons: list[tuple[str, Path]] = []
    for folder in ("icon_blocks", "icon_faces"):
        directory = ASSETS_DIR / "icons" / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.png")):
            label = path.stem.replace("_", " ").title()
            icons.append((label, path))
    return icons


class ProfileEditorPage(QWidget):
    """In-app two-column page to create a new profile or edit an existing one."""

    back_requested = pyqtSignal()
    profile_saved = pyqtSignal(dict, bool)  # (saved_record, is_new)

    def __init__(
        self,
        runner: ServiceRunner,
        colors: dict[str, str],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._runner = runner
        self._colors = colors
        self._existing_profile: dict | None = None
        self._is_new = True
        self._wisc = False
        self._brackets: dict = {}
        self._existing_profiles: list[dict] = []
        self._versions_task = LatestServiceTask(runner)
        self._loader_task = LatestServiceTask(runner)
        self._catalog: list[dict] = []
        self._latest_release: str | None = None
        self._name_customized = False
        self._folder_customized = False
        self._icon_value = "grass_block.png"
        self._custom_banner = ""
        self._current_loader = "Vanilla"
        self._preview_artwork = ASSETS_DIR / "version-art" / "java-edition.webp"

        root = QVBoxLayout(self)
        root.setContentsMargins(*theme.PAGE_MARGINS)
        root.setSpacing(theme.PAGE_SPACING)

        # --- Header bar ---
        header = PageHeader("New profile")
        self.page_title = header.title
        root.addWidget(header)

        # --- Scrollable centered body ---
        scroll = QScrollArea()
        scroll.setObjectName("contentScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.viewport().setAutoFillBackground(False)
        enable_smooth_scroll(scroll)

        scroll_body = QWidget()
        scroll_body.setObjectName("contentScrollBody")
        body_layout = QVBoxLayout(scroll_body)
        body_layout.setContentsMargins(0, 4, 8, 12)
        body_layout.addStretch(1)
        center_wrap = QHBoxLayout()
        center_wrap.setContentsMargins(0, 0, 0, 0)
        center_wrap.addStretch(1)

        container = QWidget()
        container.setMaximumWidth(880)
        columns = QHBoxLayout(container)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(20)
        columns.setAlignment(Qt.AlignmentFlag.AlignTop)

        # === LEFT COLUMN: Live Preview + 4x4 Icon Grid ===
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(14)

        self._preview_card = ProfileCard(
            "Latest",
            "Latest \u00b7 Vanilla",
            self._preview_artwork,
            resolve_profile_icon_path(self._icon_value),
            self._colors["btn_primary"],
            self,
        )
        self._preview_card.setCheckable(False)
        self._preview_card.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._preview_card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        left_col.addWidget(self._preview_card)

        self.icon_panel = GlassPanel(radius=theme.RADIUS_CARD)
        self.icon_panel.setObjectName("profileIconPanel")
        self.icon_panel.setStyleSheet("""
            QPushButton#profileIconTile, QPushButton#profileBannerReset {
                padding: 0;
            }
        """)
        icon_layout = QVBoxLayout(self.icon_panel)
        icon_padding = 14
        icon_layout.setContentsMargins(icon_padding, icon_padding, icon_padding, icon_padding)
        icon_layout.setSpacing(10)
        icon_layout.addWidget(text_label("Profile icon", theme.FONT_DETAIL, muted=True))

        icon_columns = 4
        tile_size = theme.FIELD_HEIGHT
        icon_grid = QGridLayout()
        icon_grid.setSpacing(theme.TOOLBAR_GAP)
        self._icon_buttons: dict[str, GlassButton] = {}
        self._icon_group = QButtonGroup(self)
        self._icon_group.setExclusive(True)
        for idx, (label, path) in enumerate(bundled_profile_icons()[:icon_columns ** 2]):
            btn = GlassButton()
            btn.setObjectName("profileIconTile")
            btn.setFixedSize(tile_size, tile_size)
            pixmap = QPixmap(str(path)).scaled(
                34,
                34,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            btn.setIcon(QIcon(pixmap))
            btn.setIconSize(QSize(34, 34))
            btn.setCheckable(True)
            btn.setToolTip(label)
            btn.setAccessibleName(label)
            btn.clicked.connect(lambda checked=False, name=path.name: self._set_icon(name))
            self._icon_group.addButton(btn)
            self._icon_buttons[path.name] = btn
            icon_grid.addWidget(btn, *divmod(idx, icon_columns))
        icon_layout.addLayout(icon_grid)

        custom_icon_btn = GlassButton("Custom image\u2026")
        custom_icon_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(custom_icon_btn, "image", size=theme.ICON_BTN)
        custom_icon_btn.clicked.connect(self._browse_custom_icon)
        icon_layout.addWidget(custom_icon_btn)

        banner_row = QHBoxLayout()
        banner_row.setSpacing(theme.TOOLBAR_GAP)
        custom_banner_btn = GlassButton("Custom banner\u2026")
        custom_banner_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(custom_banner_btn, "image", size=theme.ICON_BTN)
        custom_banner_btn.clicked.connect(self._browse_custom_banner)
        banner_row.addWidget(custom_banner_btn, 1)
        self.clear_banner_btn = GlassButton()
        self.clear_banner_btn.setObjectName("profileBannerReset")
        self.clear_banner_btn.setFixedSize(theme.COMPACT_HEIGHT, theme.COMPACT_HEIGHT)
        self.clear_banner_btn.setToolTip("Reset custom banner")
        self.clear_banner_btn.setAccessibleName("Reset custom banner")
        bind_button_icon(self.clear_banner_btn, "rotate-ccw", size=theme.ICON_BTN)
        self.clear_banner_btn.clicked.connect(self._clear_custom_banner)
        self.clear_banner_btn.setVisible(False)
        banner_row.addWidget(self.clear_banner_btn)
        icon_layout.addLayout(banner_row)

        left_col.addWidget(self.icon_panel)
        left_col.addStretch(1)

        left_widget = QWidget()
        grid_width = icon_columns * tile_size + (icon_columns - 1) * icon_grid.spacing()
        left_widget.setFixedWidth(grid_width + 2 * icon_padding)
        left_widget.setLayout(left_col)
        columns.addWidget(left_widget, 0, Qt.AlignmentFlag.AlignTop)

        # === RIGHT COLUMN: Structured Form ===
        right_col = QVBoxLayout()
        right_col.setSpacing(14)

        self.form_panel = GlassPanel(radius=theme.RADIUS_CARD)
        self.form_panel.setObjectName("profileFormPanel")
        form = QVBoxLayout(self.form_panel)
        form.setContentsMargins(20, 18, 20, 20)
        form.setSpacing(14)

        # Profile Name
        name_group = QVBoxLayout()
        name_group.setSpacing(6)
        name_group.addWidget(text_label("Profile name", theme.FONT_DETAIL, muted=True))
        self.name_edit = GlassLineEdit()
        self.name_edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.name_edit.setPlaceholderText("Defaults to the selected version")
        self.name_edit.textEdited.connect(self._on_name_edited)
        name_group.addWidget(self.name_edit)
        form.addLayout(name_group)

        # Mod Loader (Segmented Pills)
        self.loader_host = QWidget()
        loader_group = QVBoxLayout(self.loader_host)
        loader_group.setContentsMargins(0, 0, 0, 0)
        loader_group.setSpacing(6)
        loader_group.addWidget(text_label("Mod loader", theme.FONT_DETAIL, muted=True))
        loader_row = QHBoxLayout()
        loader_row.setSpacing(6)
        self._loader_group = QButtonGroup(self)
        self._loader_group.setExclusive(True)
        self._loader_buttons: dict[str, GlassButton] = {}
        for name in LOADERS:
            btn = GlassButton(name)
            btn.setCheckable(True)
            btn.setFixedHeight(theme.COMPACT_HEIGHT)
            btn.clicked.connect(lambda checked=False, l=name: self._select_loader(l))
            self._loader_group.addButton(btn)
            self._loader_buttons[name] = btn
            loader_row.addWidget(btn, 1)
        loader_group.addLayout(loader_row)
        form.addWidget(self.loader_host)

        # Minecraft Version + Loader Version side-by-side
        ver_row = QHBoxLayout()
        ver_row.setSpacing(12)

        mc_col = QVBoxLayout()
        mc_col.setSpacing(6)
        mc_col.addWidget(text_label("Minecraft version", theme.FONT_DETAIL, muted=True))
        self.mc_combo = LauncherComboBox(
            height=theme.FIELD_HEIGHT,
            min_width=160,
            max_width=16777215,
        )
        self.mc_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mc_combo.currentTextChanged.connect(self._on_mc_version_changed)
        mc_col.addWidget(self.mc_combo)
        ver_row.addLayout(mc_col, 1)

        self.loader_version_host = QWidget()
        lv_col = QVBoxLayout(self.loader_version_host)
        lv_col.setContentsMargins(0, 0, 0, 0)
        lv_col.setSpacing(6)
        self.loader_label = text_label("Loader version", theme.FONT_DETAIL, muted=True)
        lv_col.addWidget(self.loader_label)
        self.loader_version_combo = LauncherComboBox(
            height=theme.FIELD_HEIGHT,
            min_width=160,
            max_width=16777215,
        )
        self.loader_version_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lv_col.addWidget(self.loader_version_combo)
        ver_row.addWidget(self.loader_version_host, 1)
        form.addLayout(ver_row)

        self.snapshots_switch = GlassSwitch("Show snapshots and older versions", False, colors["btn_primary"])
        self.snapshots_switch.toggled.connect(self._populate_mc_versions)
        form.addWidget(self.snapshots_switch)

        self.wisc_options = QWidget()
        wisc_options_layout = QVBoxLayout(self.wisc_options)
        wisc_options_layout.setContentsMargins(0, 0, 0, 0)
        wisc_options_layout.setSpacing(theme.CONTENT_ROW_GAP)
        self.client_hint = text_label(
            "Wisc Client is included and required for this instance.",
            theme.FONT_DETAIL, muted=True,
        )
        self.client_hint.setWordWrap(True)
        wisc_options_layout.addWidget(self.client_hint)
        self.fps_boost_switch = GlassSwitch(
            "FPS Boost",
            True,
            colors["btn_primary"],
        )
        wisc_options_layout.addWidget(self.fps_boost_switch)
        self.wisc_options.hide()
        form.addWidget(self.wisc_options)

        # Instance & Folder
        self.instance_switch = GlassSwitch("Isolated instance folder", True, colors["btn_primary"])
        self.instance_switch.toggled.connect(self._on_instance_toggled)
        form.addWidget(self.instance_switch)

        self.folder_host = QWidget()
        f_col = QVBoxLayout(self.folder_host)
        f_col.setContentsMargins(0, 0, 0, 0)
        f_col.setSpacing(6)
        f_col.addWidget(text_label("Instance folder name", theme.FONT_DETAIL, muted=True))
        self.folder_edit = GlassLineEdit()
        self.folder_edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.folder_edit.setPlaceholderText("Auto-generated from profile name")
        self.folder_edit.textEdited.connect(self._on_folder_edited)
        f_col.addWidget(self.folder_edit)
        form.addWidget(self.folder_host)

        self.instance_hint = text_label(
            "Instance folder location cannot be changed after creation.",
            theme.FONT_DETAIL,
            muted=True,
        )
        self.instance_hint.setWordWrap(True)
        self.instance_hint.setVisible(False)
        form.addWidget(self.instance_hint)

        # Advanced (Collapsible)
        self.advanced_toggle = GlassButton("Advanced options  \u25be")
        self.advanced_toggle.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(self.advanced_toggle, "sliders", size=theme.ICON_BTN)
        self.advanced_toggle.clicked.connect(self._toggle_advanced)
        form.addWidget(self.advanced_toggle, 0, Qt.AlignmentFlag.AlignLeft)

        self.advanced_host = QWidget()
        adv_layout = QHBoxLayout(self.advanced_host)
        adv_layout.setContentsMargins(0, 0, 0, 0)
        adv_layout.setSpacing(12)

        mem_col = QVBoxLayout()
        mem_col.setSpacing(6)
        mem_col.addWidget(text_label("Memory (MB, optional)", theme.FONT_DETAIL, muted=True))
        self.memory_edit = GlassLineEdit()
        self.memory_edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.memory_edit.setPlaceholderText("Global default")
        mem_col.addWidget(self.memory_edit)
        adv_layout.addLayout(mem_col, 1)

        jvm_col = QVBoxLayout()
        jvm_col.setSpacing(6)
        jvm_col.addWidget(text_label("JVM arguments (optional)", theme.FONT_DETAIL, muted=True))
        self.jvm_edit = GlassLineEdit()
        self.jvm_edit.setFixedHeight(theme.FIELD_HEIGHT)
        self.jvm_edit.setPlaceholderText("e.g. -XX:+UseG1GC")
        jvm_col.addWidget(self.jvm_edit)
        adv_layout.addLayout(jvm_col, 2)

        self.advanced_host.setVisible(False)
        form.addWidget(self.advanced_host)

        # Error & Footer inside right column
        self.error = text_label("", theme.FONT_DETAIL)
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #F38BA8;")
        self.error.hide()
        form.addWidget(self.error)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        self.cancel_btn = GlassButton("Cancel")
        self.cancel_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        bind_button_icon(self.cancel_btn, "close", size=theme.ICON_BTN)
        self.cancel_btn.clicked.connect(self.back_requested.emit)
        footer.addWidget(self.cancel_btn)
        self.save_btn = GlassButton("Create profile", accented=True)
        self.save_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        bind_button_icon(self.save_btn, "check", size=theme.ICON_BTN)
        self.save_btn.clicked.connect(self._save)
        footer.addWidget(self.save_btn)
        form.addLayout(footer)

        right_col.addWidget(self.form_panel)
        right_col.addStretch(1)
        columns.addLayout(right_col, 1)

        center_wrap.addWidget(container, 1)
        center_wrap.addStretch(1)
        body_layout.addLayout(center_wrap)
        body_layout.addStretch(1)
        scroll.setWidget(scroll_body)
        root.addWidget(scroll, 1)

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._colors = colors
        accent = colors["btn_primary"]
        self.snapshots_switch.set_accent(accent)
        self.instance_switch.set_accent(accent)
        self.fps_boost_switch.set_accent(accent)
        self._refresh_preview()

    def open_profile(
        self,
        profile: dict | None = None,
        existing_profiles: list[dict] | None = None,
        *,
        wisc_client: bool = False,
    ) -> None:
        """Reset and populate the page for creating or editing a profile."""
        self._versions_task.invalidate()
        self._loader_task.invalidate()
        self._existing_profile = dict(profile) if profile else None
        self._is_new = self._existing_profile is None
        self._wisc = bool(wisc_client) if self._is_new else client.is_client_enabled(self._existing_profile)
        self._brackets = client.load_brackets() if self._wisc else {}
        self._catalog = []
        self._latest_release = None
        self.loader_host.setVisible(not self._wisc)
        self.snapshots_switch.setVisible(not self._wisc)
        self.wisc_options.setVisible(self._wisc)
        fps_enabled = (self._is_new and self._wisc) or client.is_fps_boost_enabled(self._existing_profile)
        self.fps_boost_switch.setChecked(fps_enabled)
        self._existing_profiles = list(existing_profiles or [])
        self._show_error("")
        self.mc_combo.blockSignals(True)
        self.mc_combo.clear()
        self.mc_combo.blockSignals(False)
        self.loader_version_combo.clear()

        title = "New profile" if self._is_new else f"Edit {self._existing_profile.get('name', 'profile')}"
        self.page_title.setText("New Wisc Client instance" if self._is_new and self._wisc else title)
        self.save_btn.setText("Create profile" if self._is_new else "Save changes")

        self._icon_value = str((self._existing_profile or {}).get("icon") or "grass_block.png")
        self._sync_icon_buttons()
        self._custom_banner = (
            banner_service.get_custom_instance_banner(self._existing_profile, launcher.minecraft_directory) or ""
            if self._existing_profile
            else ""
        )
        self.clear_banner_btn.setVisible(bool(self._custom_banner))

        name = str((self._existing_profile or {}).get("name") or "")
        self._name_customized = bool(name.strip())
        self.name_edit.setText(name)
        self.name_edit.setPlaceholderText("Defaults to the selected version")

        initial_loader = str((self._existing_profile or {}).get("loader") or "Vanilla")
        if self._is_new and self._wisc:
            initial_loader = "Fabric"
        self._current_loader = initial_loader if initial_loader in LOADERS else "Vanilla"
        self.loader_label.setText(f"{self._current_loader} Loader version" if self._wisc else "Loader version")
        for loader_name, btn in self._loader_buttons.items():
            btn.setChecked(loader_name == self._current_loader)

        self.snapshots_switch.blockSignals(True)
        self.snapshots_switch.setChecked(False)
        self.snapshots_switch.blockSignals(False)

        initial_instance = bool((self._existing_profile or {}).get("is_instance", True))
        self.instance_switch.blockSignals(True)
        self.instance_switch.setChecked(initial_instance)
        self.instance_switch.setEnabled(self._is_new and not self._wisc)
        self.instance_switch.blockSignals(False)

        self._folder_customized = False
        folder_name = str((self._existing_profile or {}).get("instance_name") or "")
        self.folder_edit.setText(folder_name)
        self.folder_edit.setReadOnly(not self._is_new)
        self.instance_hint.setVisible(not self._is_new)

        mem = (self._existing_profile or {}).get("memory_mb")
        self.memory_edit.setText(str(mem) if mem else "")
        jvm = str((self._existing_profile or {}).get("jvm_args") or "")
        self.jvm_edit.setText(jvm)
        has_advanced = bool(mem or jvm)
        self.advanced_host.setVisible(has_advanced)
        self.advanced_toggle.setText("Advanced options  \u25b4" if has_advanced else "Advanced options  \u25be")

        self._on_instance_toggled(self.instance_switch.isChecked())
        self._update_loader_visibility()
        self._refresh_preview()
        self._load_versions()

    def hideEvent(self, event) -> None:
        self._versions_task.invalidate()
        self._loader_task.invalidate()
        super().hideEvent(event)

    def _sync_icon_buttons(self) -> None:
        self._icon_group.setExclusive(False)
        for name, btn in self._icon_buttons.items():
            btn.setChecked(name == self._icon_value)
        self._icon_group.setExclusive(True)

    def _refresh_preview(self) -> None:
        mc_ver = self.mc_combo.currentText().strip() or str(
            (self._existing_profile or {}).get("minecraft_version") or "Latest"
        )
        display_name = self.name_edit.text().strip() or self._default_name(mc_ver)
        details = f"{mc_ver} \u00b7 {self._current_loader}"
        icon_path = resolve_profile_icon_path(self._icon_value)
        if self._custom_banner and Path(self._custom_banner).is_file():
            artwork_path = Path(self._custom_banner)
        else:
            resolved = artwork_service.resolve_background_artwork(
                {"minecraft_version": mc_ver},
                launcher.minecraft_directory,
            )
            artwork_path = Path(resolved.source) if resolved.source else self._preview_artwork
        self._preview_card.set_accent(self._colors["btn_primary"])
        self._preview_card.set_preview(display_name, details, icon_path, artwork_path)

    def _set_icon(self, value: str) -> None:
        self._icon_value = value
        self._sync_icon_buttons()
        self._refresh_preview()

    def _browse_custom_icon(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self, "Select Profile Icon", "", "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if selected:
            self._set_icon(selected)

    def _browse_custom_banner(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self, "Select Profile Banner", "", "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if selected:
            self._custom_banner = selected
            self.clear_banner_btn.setVisible(True)
            self._refresh_preview()

    def _clear_custom_banner(self) -> None:
        self._custom_banner = ""
        self.clear_banner_btn.setVisible(False)
        self._refresh_preview()

    def _on_name_edited(self, text: str) -> None:
        self._name_customized = bool(text.strip())
        if self._is_new and not self._folder_customized and self.instance_switch.isChecked():
            self._suggest_folder_name()
        self._refresh_preview()

    def _on_folder_edited(self, text: str) -> None:
        self._folder_customized = bool(text.strip())

    def _default_name(self, version: str) -> str:
        return f"Wisc Client {version}".strip() if self._wisc else version

    def _suggest_folder_name(self) -> None:
        raw = self.name_edit.text().strip() or self._default_name(self.mc_combo.currentText().strip()) or "instance"
        try:
            suggested = profile_service.instance_folder_name("", raw)
        except ValueError:
            suggested = "instance"
        self.folder_edit.setText(suggested)

    def _on_instance_toggled(self, checked: bool) -> None:
        self.folder_host.setVisible(checked)
        if checked and self._is_new and not self._folder_customized:
            self._suggest_folder_name()

    def _toggle_advanced(self) -> None:
        visible = not self.advanced_host.isVisible()
        self.advanced_host.setVisible(visible)
        self.advanced_toggle.setText("Advanced options  \u25b4" if visible else "Advanced options  \u25be")

    def _select_loader(self, loader_name: str) -> None:
        self._current_loader = loader_name
        self._update_loader_visibility()
        self._refresh_loader_versions()
        self._refresh_preview()

    def _update_loader_visibility(self) -> None:
        self.loader_version_host.setVisible(self._current_loader != "Vanilla")

    def _load_versions(self) -> None:
        local_versions, local_latest = launcher.get_local_version_catalog()
        if local_versions:
            self._catalog = local_versions
            self._latest_release = local_latest
            self._populate_mc_versions()

        self._versions_task.submit(
            launcher.get_version_catalog,
            self._on_versions_loaded,
            lambda err: None,
        )

    def _on_versions_loaded(self, result: tuple[list[dict], str | None, bool]) -> None:
        versions, latest_release, _online = result
        if versions:
            self._catalog = versions
            self._latest_release = latest_release
            self._populate_mc_versions()
        if self._wisc and not self.mc_combo.count():
            self._show_error("No supported Wisc Client releases found. Check your connection or choose Custom.")

    def _populate_mc_versions(self) -> None:
        show_all = self.snapshots_switch.isChecked()
        current = self.mc_combo.currentText() or str((self._existing_profile or {}).get("minecraft_version") or "")
        filtered = [
            v["id"] for v in self._catalog
            if show_all or v.get("type") == "release"
        ]
        if current and current not in filtered:
            filtered.insert(0, current)
        if not filtered and self._latest_release:
            filtered = [self._latest_release]
        if self._wisc:
            filtered = [v for v in filtered if re.fullmatch(r"[0-9]+(?:[.][0-9]+){1,2}", v)
                        and client.match_bracket(v, "Fabric", self._brackets)]

        self.mc_combo.blockSignals(True)
        self.mc_combo.clear()
        self.mc_combo.addItems(filtered)
        if current and current in filtered:
            self.mc_combo.setCurrentText(current)
        elif self._latest_release and self._latest_release in filtered:
            self.mc_combo.setCurrentText(self._latest_release)
        self.mc_combo.blockSignals(False)
        self._on_mc_version_changed(self.mc_combo.currentText())

    def _on_mc_version_changed(self, mc_version: str) -> None:
        if not self._name_customized and mc_version:
            self.name_edit.setPlaceholderText(self._default_name(mc_version))
            if self._is_new and not self._folder_customized and self.instance_switch.isChecked():
                self._suggest_folder_name()
        self._refresh_loader_versions()
        self._refresh_preview()

    def _refresh_loader_versions(self) -> None:
        self._loader_task.invalidate()
        loader_name = self._current_loader
        mc_version = self.mc_combo.currentText().strip()
        if loader_name == "Vanilla" or not mc_version:
            self.loader_version_combo.clear()
            return

        self.loader_version_combo.clear()
        self.loader_version_combo.addItem("Loading\u2026")
        self.loader_version_combo.setEnabled(False)

        stable_only = self._wisc

        def fetch() -> list[str]:
            mod_loader = launcher.get_mod_loader(loader_name)
            return mod_loader.get_loader_versions(mc_version, stable_only)

        self._loader_task.submit(fetch, self._on_loader_versions_loaded, self._on_loader_versions_failed)

    def _on_loader_versions_loaded(self, versions: list[str]) -> None:
        self.loader_version_combo.setEnabled(True)
        self.loader_version_combo.clear()
        existing_lv = str((self._existing_profile or {}).get("loader_version") or "")
        items = list(versions or [])
        if self._wisc and (minimum := self._brackets.get("loader_min")):
            items = [v for v in items if fabric_loader_satisfies(v, f">={minimum}")]
        if existing_lv and existing_lv not in items:
            items.insert(0, existing_lv)
        if not items:
            self.loader_version_combo.addItem("No versions found")
            self.loader_version_combo.setEnabled(False)
            return
        self.loader_version_combo.addItems(items)
        if existing_lv and existing_lv in items:
            self.loader_version_combo.setCurrentText(existing_lv)

    def _on_loader_versions_failed(self, _error: Exception) -> None:
        self.loader_version_combo.clear()
        existing_lv = str((self._existing_profile or {}).get("loader_version") or "")
        if existing_lv:
            self.loader_version_combo.addItem(existing_lv)
            self.loader_version_combo.setEnabled(True)
        else:
            self.loader_version_combo.addItem("Unavailable offline")
            self.loader_version_combo.setEnabled(False)

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(bool(message))

    def _reconcile_fps_boost(self, profile: dict) -> None:
        if not client.is_client_enabled(profile):
            return
        from wisc.services import perf_mods

        try:
            game_dir = launcher.get_profile_game_directory(profile)
            enabled = client.is_fps_boost_enabled(profile)

            def report(result) -> None:
                if result.disabled:
                    launcher.append_launcher_log(
                        f"[WiscClient] Disabled FPS Boost mods: {', '.join(result.disabled)}"
                    )
                for error in result.errors:
                    launcher.append_launcher_log(f"[WiscClient] FPS mod state unchanged: {error}")

            def report_error(error: Exception) -> None:
                launcher.append_launcher_log(f"[WiscClient] FPS mod setting could not be applied: {error}")

            self._runner.submit(
                lambda: perf_mods.reconcile_auto_perf_mods(game_dir, enabled),
                report,
                report_error,
            )
        except Exception as exc:
            launcher.append_launcher_log(f"[WiscClient] FPS mod setting could not be applied: {exc}")

    def _save(self) -> None:
        self._show_error("")
        mc_version = self.mc_combo.currentText().strip()
        if not mc_version:
            self._show_error("Select a Minecraft version.")
            return

        loader_name = self._current_loader
        if self._wisc and client.match_bracket(mc_version, loader_name, self._brackets) is None:
            self._show_error("Select a supported Minecraft version and loader for this Wisc Client instance.")
            return
        loader_version = ""
        if loader_name != "Vanilla":
            lv = self.loader_version_combo.currentText().strip()
            if not lv or lv in ("Loading\u2026", "No versions found", "Unavailable offline"):
                self._show_error(f"Select a valid {loader_name} version.")
                return
            loader_version = lv

        memory_text = self.memory_edit.text().strip()
        memory_mb: int | None = None
        if memory_text:
            try:
                memory_mb = int(memory_text)
                if memory_mb < 512:
                    raise ValueError
            except ValueError:
                self._show_error("Memory override must be an integer of at least 512 MB.")
                return

        name = self.name_edit.text().strip() or self._default_name(mc_version)
        is_instance = self.instance_switch.isChecked()
        folder_name = self.folder_edit.text().strip()

        record = dict(self._existing_profile) if self._existing_profile else {
            "id": str(uuid.uuid4()),
        }
        record["name"] = name
        record["minecraft_version"] = mc_version
        record["loader"] = loader_name
        record["loader_version"] = loader_version
        record["wisc_client_enabled"] = self._wisc
        record["wisc_client_fps_boost"] = self._wisc and self.fps_boost_switch.isChecked()
        record["icon"] = self._icon_value
        if self._custom_banner and Path(self._custom_banner).is_file():
            cache_dir = banner_service.get_banner_cache_dir()
            if Path(self._custom_banner).parent != cache_dir:
                saved_banner = banner_service.save_custom_banner_image(record["id"], self._custom_banner)
                record["custom_banner"] = saved_banner or self._custom_banner
            else:
                record["custom_banner"] = self._custom_banner
        else:
            record["custom_banner"] = ""
        record["is_instance"] = is_instance
        if loader_name == "Vanilla":
            record["version_id"] = mc_version
        else:
            try:
                record["version_id"] = launcher.get_mod_loader(loader_name).get_installed_version(
                    mc_version, loader_version,
                )
            except Exception:
                record.pop("version_id", None)

        if memory_mb is not None:
            record["memory_mb"] = memory_mb
        else:
            record.pop("memory_mb", None)

        jvm_args = self.jvm_edit.text().strip()
        if jvm_args:
            record["jvm_args"] = jvm_args
        else:
            record.pop("jvm_args", None)

        from wisc.core import storage
        if self._is_new:
            try:
                saved = profile_service.save_new_profile(
                    record, launcher.minecraft_directory, folder_name, storage,
                )
            except Exception as exc:
                self._show_error(str(exc) or "Could not create profile.")
                return
            self._reconcile_fps_boost(saved)
            self.profile_saved.emit(saved, True)
        else:
            installations = storage.load_installations()
            updated = False
            for idx, item in enumerate(installations):
                if item.get("id") == record["id"]:
                    installations[idx] = record
                    updated = True
                    break
            if not updated:
                installations.append(record)
            storage.save_installations(installations)
            self._reconcile_fps_boost(record)
            self.profile_saved.emit(record, False)


def confirm_delete_profile(
    parent: QWidget,
    profile_name: str,
    is_instance: bool,
    colors: dict[str, str],
) -> tuple[bool, bool]:
    """Prompt the user to confirm deleting a profile and optionally its instance files."""
    dialog = LauncherDialog("Delete profile", parent, width=500)
    layout = dialog.body
    msg = text_label(
        f"Remove ‘{profile_name}’ from your library?",
        theme.FONT_BODY,
        muted=True,
    )
    msg.setWordWrap(True)
    layout.addWidget(msg)

    delete_files_switch: GlassSwitch | None = None
    if is_instance:
        delete_files_switch = GlassSwitch(
            "Also delete instance folder and saves from disk",
            False,
            colors["btn_primary"],
        )
        layout.addWidget(delete_files_switch)

    footer = dialog.footer
    footer.addStretch(1)
    cancel_btn = GlassButton("Cancel")
    cancel_btn.setFixedHeight(theme.BUTTON_HEIGHT)
    bind_button_icon(cancel_btn, "close", size=theme.ICON_BTN)
    cancel_btn.clicked.connect(dialog.reject)
    footer.addWidget(cancel_btn)
    delete_btn = GlassButton("Delete", accented=True)
    delete_btn.setFixedHeight(theme.BUTTON_HEIGHT)
    bind_button_icon(delete_btn, "trash", size=theme.ICON_BTN, colors=colors)
    delete_btn.clicked.connect(dialog.accept)
    footer.addWidget(delete_btn)

    confirmed = dialog.exec() == QDialog.DialogCode.Accepted
    delete_files = bool(delete_files_switch and delete_files_switch.isChecked())
    return confirmed, delete_files
