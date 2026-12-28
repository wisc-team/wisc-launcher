"""PyQt6 frontend for Wisc Launcher."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import importlib
from math import ceil
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Sequence

from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QRectF, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QKeySequence, QLinearGradient, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget,
)

from wisc.core.credentials import redact_credentials
from wisc.core.paths import ASSETS_DIR
from wisc.core.themes import get_theme_names
from wisc.ui import performance, theme
from wisc.ui.dialogs import MessageDialog
from wisc.ui.components import (
    ArtworkBackground, PageHeader, RadialPageReveal, SkeletonList, SmoothScrollFilter, StaggeredReveal,
    resolve_profile_icon_path, text_label,
)
from wisc.ui.home import HomePage, HomeProfile
from wisc.ui.icons import refresh_themed_icons
from wisc.ui.images import ContentImages
from wisc.ui.intro import StartupIntroOverlay
from wisc.ui.logs import GameLogsWindow
from wisc.ui.progress import ProgressHost
from wisc.ui.tasks import ServiceRunner
from wisc.ui.theme import (
    DEFAULT_THEME, dark_palette, get_theme, install_focus_cues, install_fonts, stylesheet,
)
from wisc.ui.toasts import NotificationSidebar, ToastHost
from wisc.ui.updates import UpdateController
from wisc.ui.window import ChromeBorderOverlay, ChromeJoin, FramelessWindow, SideRail, TitleBar

if TYPE_CHECKING:
    from wisc.mods.curseforge import CurseForgeClient
    from wisc.services.discord_presence import DiscordPresence


_TAB_PAGES = {
    "installations": ("library", "Library"),
    "skins": ("skins", "Skins"),
    "mods": ("mods", "Mods & Modpacks"),
    "friends": ("friends", "Friends"),
    "options": ("options", "Settings"),
}


def preview_profiles() -> list[HomeProfile]:
    """Bundled sample profiles; the UI preview never reads or changes game data."""
    icons = ASSETS_DIR / "icons" / "icon_blocks"
    covers = ASSETS_DIR / "version-art"
    return [
        HomeProfile("latest", "Latest Release", "26.4.1", "Vanilla",
                    covers / "deep-freeze.webp", icons / "grass_block.png", False),
        HomeProfile("survival", "Survival", "1.21.1", "Vanilla",
                    covers / "tricky-trials.webp", icons / "grass_block.png"),
        HomeProfile("fabric", "Fabric Adventure", "1.20.1", "Fabric",
                    covers / "trails-and-tales.webp", icons / "diamond_ore.png"),
        HomeProfile("creative", "Creative", "1.16.5", "Vanilla",
                    covers / "nether-update.webp", icons / "crafting_table.png"),
    ]


DEFAULT_FALLBACK_VERSION = "1.21.11"


def _create_default_latest_profile() -> list[dict[str, object]]:
    """Seed a single Vanilla profile named after the latest release on first launch."""
    import uuid
    from wisc.core import storage
    from wisc.services import launcher, profiles as profile_service

    latest_version, is_online = launcher.get_latest_release_version()
    version = latest_version or DEFAULT_FALLBACK_VERSION
    record: dict[str, object] = {
        "id": str(uuid.uuid4()),
        "name": version,
        "minecraft_version": version,
        "loader": "Vanilla",
        "loader_version": "",
        "icon": "grass_block",
        "custom_banner": "",
        "is_instance": False,
        "version_id": version,
    }
    saved = profile_service.save_new_profile(
        record, launcher.minecraft_directory, "", storage,
    )
    if is_online and latest_version:
        storage.save_installations(
            storage.load_installations(),
            latest_release_id=latest_version,
        )
    return [saved]


def _load_saved_profiles() -> tuple[list[HomeProfile], dict[str, dict]]:
    from wisc.core.storage import INSTALLATIONS_FILE, load_installations, load_profile_order

    raw_list = load_installations()
    if not raw_list:
        if INSTALLATIONS_FILE.exists():
            return [], {}
        try:
            raw_list = _create_default_latest_profile()
        except Exception:
            return [], {}

    order = load_profile_order()
    if order:
        order_index = {pid: idx for idx, pid in enumerate(order)}
        raw_list = sorted(
            raw_list,
            key=lambda item: order_index.get(str(item.get("id", "")), len(order_index)),
        )

    from wisc.services import launcher
    from wisc.services.artwork import resolve_background_artwork

    try:
        installed_ids = {item["version_id"] for item in launcher.get_installed_versions()}
    except Exception:
        installed_ids = set()
    profiles: list[HomeProfile] = []
    raw_by_id: dict[str, dict] = {}
    fallback_art = ASSETS_DIR / "version-art" / "java-edition.webp"
    for item in raw_list:
        pid = str(item.get("id", ""))
        if not pid:
            continue
        raw_by_id[pid] = dict(item)
        version = str(item.get("minecraft_version") or item.get("version_id") or "")
        loader_name = str(item.get("loader") or "Vanilla")
        vid = launcher.get_profile_version_id(item) or version
        art_value = resolve_background_artwork(item, launcher.minecraft_directory)
        art_path = Path(art_value.source) if art_value and art_value.source else fallback_art
        if not art_path.is_file():
            art_path = fallback_art
        icon_path = resolve_profile_icon_path(item.get("icon"))
        profiles.append(
            HomeProfile(
                id=pid,
                name=str(item.get("name") or "Minecraft"),
                version=version,
                loader=loader_name,
                artwork=art_path,
                icon=icon_path,
                installed=(vid in installed_ids),
                last_played=(
                    float(item["last_played"])
                    if isinstance(item.get("last_played"), (int, float))
                    else None
                ),
                wisc_client=(item.get("wisc_client_enabled") is True),
                fps_boost=(item.get("wisc_client_enabled") is True and item.get("wisc_client_fps_boost") is True),
            )
        )
    if not profiles:
        return [], {}
    return profiles, raw_by_id


@dataclass(frozen=True)
class _StartupData:
    theme_name: str
    profiles: list[HomeProfile]
    raw_profiles: dict[str, dict]
    presence: DiscordPresence
    settings: dict[str, object] = field(default_factory=dict)


@performance.timed("startup.prepare")
def _prepare_startup(profiles: Sequence[HomeProfile] | None) -> _StartupData:
    from wisc.core.storage import DATA_DIR, load_settings, load_theme_choice
    from wisc.services.discord_presence import DiscordPresence, SkinPortraitCache

    theme_name = load_theme_choice(get_theme_names())
    settings = load_settings()
    if profiles is None:
        loaded_profiles, raw_profiles = _load_saved_profiles()
    else:
        loaded_profiles, raw_profiles = list(profiles), {}
    presence = DiscordPresence(
        enabled=bool(settings.get("discord_rpc", True)),
        show_skin=bool(settings.get("discord_rpc_show_skin", True)),
        show_details=bool(settings.get("discord_rpc_show_details", True)),
        show_buttons=bool(settings.get("discord_rpc_show_buttons", True)),
        portrait_cache=SkinPortraitCache(DATA_DIR / "discord_portraits.json"),
    )
    return _StartupData(theme_name, loaded_profiles, raw_profiles, presence, settings)


class _ContentBackdrop(QWidget):
    """Paints the bottom-to-mid frosted blur gradient on Home across pages and ProgressHost."""

    def __init__(self, background: ArtworkBackground, parent: QWidget | None = None):
        super().__init__(parent)
        self._background = background
        self._home_gradient = True
        self._home_gradient_progress = 1.0
        self._home_gradient_anim = QVariantAnimation(self)
        self._home_gradient_anim.setDuration(380)
        self._home_gradient_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._home_gradient_anim.valueChanged.connect(self._on_home_gradient_step)
        self._cache: QImage | None = None
        self._cache_key: tuple[int, int, float, int] | None = None

    def _on_home_gradient_step(self, value: object) -> None:
        self._home_gradient_progress = float(value)
        if self._home_gradient_progress <= 0.005:
            self._cache = self._cache_key = None
        self.update()

    def set_home_gradient(self, enabled: bool, *, animate: bool = True) -> None:
        target = float(enabled)
        if self._home_gradient == enabled and (animate or self._home_gradient_progress == target):
            return
        self._home_gradient = enabled
        self._home_gradient_anim.stop()
        if not animate or not self.isVisible() or self._background.appearance.reduce_motion:
            self._on_home_gradient_step(target)
            return
        self._home_gradient_anim.setStartValue(self._home_gradient_progress)
        self._home_gradient_anim.setEndValue(target)
        self._home_gradient_anim.start()

    def _ensure_cache(self) -> QImage | None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return None
        dpr = max(1.0, float(self.devicePixelRatioF()))
        fading = bool(getattr(self._background, "is_fading", False))
        artwork_revision = int(getattr(self._background, "artwork_revision", 0))
        key = (w, h, dpr, artwork_revision)
        if not fading and self._cache is not None and self._cache_key == key:
            return self._cache

        width, height = max(1, ceil(w * dpr)), max(1, ceil(h * dpr))
        img = self._cache
        if img is None or (img.width(), img.height(), img.devicePixelRatio()) != (width, height, dpr):
            img = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)

        painter = QPainter(img)
        origin = self._background.mapFromGlobal(self.mapToGlobal(QPoint(0, 0)))
        painter.save()
        painter.translate(-origin.x(), -origin.y())
        self._background.paint_artwork(painter, frosted=True)
        painter.restore()
        painter.fillRect(QRectF(0.0, 0.0, float(w), float(h)), QColor(0, 0, 0, 96))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        mask = QLinearGradient(0.0, h * 0.50, 0.0, h * 0.86)
        mask.setColorAt(0.0, QColor(0, 0, 0, 0))
        mask.setColorAt(0.22, QColor(0, 0, 0, 48))
        mask.setColorAt(0.45, QColor(0, 0, 0, 145))
        mask.setColorAt(0.70, QColor(0, 0, 0, 225))
        mask.setColorAt(1.0, QColor(0, 0, 0, 255))
        painter.fillRect(QRectF(0.0, 0.0, float(w), float(h)), mask)
        painter.end()

        self._cache = img
        self._cache_key = None if fading else key
        return img

    def paint_home_gradient(self, painter: QPainter) -> None:
        if self._home_gradient_progress > 0.005 and (cache := self._ensure_cache()) is not None:
            painter.save()
            painter.setOpacity(self._home_gradient_progress)
            painter.drawImage(0, 0, cache)
            painter.restore()

    def paintEvent(self, event) -> None:
        if self._home_gradient_progress > 0.005:
            with QPainter(self) as painter:
                self.paint_home_gradient(painter)
        super().paintEvent(event)


class _TabLoadingPage(QWidget):
    painted = pyqtSignal(int)

    def __init__(self) -> None:
        super().__init__()
        self._ticket: int | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.PAGE_MARGINS)
        layout.setSpacing(theme.PAGE_SPACING)
        self._heading = PageHeader("")
        self._skeleton = SkeletonList()
        self._error = text_label("", theme.FONT_BODY, muted=True)
        self._error.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self._heading)
        layout.addWidget(self._skeleton, 1)
        layout.addWidget(self._error, 1)

    def begin(self, title: str, mode: str, ticket: int) -> None:
        self._ticket = ticket
        self._heading.title.setText(title)
        self._error.hide()
        self._skeleton.set_layout_mode(mode)
        self._skeleton.show()
        self.update()

    def fail(self) -> None:
        self._ticket = None
        self._skeleton.hide()
        self._error.setText("Could not open this page. Select the tab to retry.")
        self._error.show()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._ticket is not None:
            ticket, self._ticket = self._ticket, None
            self.painted.emit(ticket)


class QtLauncherWindow(FramelessWindow):
    page_requested = pyqtSignal(str)
    launch_progress = pyqtSignal(object, object)
    log_line_received = pyqtSignal(str, tuple)
    game_exited = pyqtSignal(int, str)

    def __init__(self, profiles: Sequence[HomeProfile] | None = None, *, defer_startup: bool = False, play_intro: bool = True):
        super().__init__()
        install_focus_cues()
        self.setWindowTitle("Wisc")
        icon_name = "wisc.ico" if sys.platform == "win32" else "wisc.png"
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "icons" / icon_name)))
        self.resize(theme.WINDOW_MIN_WIDTH, theme.WINDOW_MIN_HEIGHT)
        self.setMinimumSize(theme.WINDOW_MIN_WIDTH, theme.WINDOW_MIN_HEIGHT)
        self._home_ready = False
        self._startup_profiles = profiles if defer_startup else None
        self._startup_token: int | None = None
        self._account_refresh_generation = 0
        self._friends = None
        self._intro_played = not play_intro
        self._intro: StartupIntroOverlay | None = None
        self.presence: DiscordPresence | None = None
        self.updater: UpdateController | None = None
        self.toasts: ToastHost | None = None
        self._logs_window: GameLogsWindow | None = None
        self._library = self._skins = self._mods = self._options = self._profile_editor = self._update_ready_page = None
        self._curseforge: CurseForgeClient | None = None
        self._profile_return_page = "home"
        self._update_return_page = "home"
        self._current_page = "home"
        self._preparations: dict[str, int] = {}
        self._prepared_modules: set[str] = set()
        self._library_preload = QTimer(self)
        self._library_preload.setSingleShot(True)
        self._library_preload.timeout.connect(self._warm_library_modules)
        self._external_sync_timer = QTimer(self)
        self._external_sync_timer.setInterval(3000)
        self._external_sync_timer.timeout.connect(self._poll_external_profiles)
        self._external_sources_stamp = None
        self._external_sync_token: int | None = None
        self._loading_page: _TabLoadingPage | None = None
        self._loading_ticket = 0
        self._loading_painted = False
        self._pending_options_subpage: str | None = None
        self._requested_mod_profile = None
        self._pack_request: tuple[str, Path | str | None] | None = None
        self._launch_token: int | None = None
        self._game_running = False
        self._focus_search_page: str | None = None
        self._launch_cancel: threading.Event | None = None
        self._last_launch_context: dict[str, object] = {}
        self._pending_crash_summary: tuple[str, str] | None = None
        self._closing = False
        self._explicit_preview = (not defer_startup) and (profiles is not None)
        self.services = ServiceRunner(self, reserve_foreground=True)
        self.log_line_received.connect(self._append_log_line)
        from wisc.services import launcher as _launcher_service

        _launcher_service.set_log_listener(lambda line: self.log_line_received.emit(line, ()))
        self.game_exited.connect(self._on_game_exited)
        QApplication.instance().aboutToQuit.connect(self._shutdown)
        if not defer_startup:
            self._build_home(_prepare_startup(profiles))

    def _start_loading_home(self) -> None:
        if self._closing or self._home_ready or self._startup_token is not None:
            return
        profiles, self._startup_profiles = self._startup_profiles, None
        self._startup_token = self.services.submit(
            lambda: _prepare_startup(profiles), self._finish_loading_home, self._startup_failed,
        )

    @performance.timed("startup.finish_home")
    def _finish_loading_home(self, data: _StartupData) -> None:
        self._startup_token = None
        if self._closing:
            return
        try:
            install_fonts()
            self._build_home(data)
        except Exception as error:
            self._startup_failed(error)
            return
        if self._intro is not None:
            self._intro.set_home_ready()
        elif "library" not in self._prepared_modules:
            self._library_preload.start(75)

    def _startup_failed(self, error: Exception) -> None:
        self._startup_token = None
        import traceback

        formatted = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        log_path = _write_crash_log(f"Startup failed:\n{formatted}")
        if not self._closing:
            if not QApplication.instance().property("wiscSmokeTest"):
                detail = f"\n\nDetails logged to:\n{log_path}" if log_path is not None else ""
                MessageDialog.critical(self, "Wisc", f"Could not open the launcher.\n\n{error}{detail}")
            self.close()

    @performance.timed("startup.build_home")
    def _build_home(self, data: _StartupData) -> None:
        self._settings = data.settings
        SmoothScrollFilter.set_scroll_distance(data.settings.get("scroll_distance"))
        self._profiles = data.profiles
        self._raw_profiles = data.raw_profiles
        self._colors = get_theme(data.theme_name)
        self._reveal = StaggeredReveal(self)
        self._tab_reveal = RadialPageReveal(self)
        self.presence = data.presence
        self.presence.start()
        self.presence.set_page("home")
        selected_id = str(data.settings.get("last_selected_profile") or "") or None if self._raw_profiles else None
        selected_profile = next((p for p in self._profiles if p.id == selected_id), None) if selected_id else None
        if selected_profile is not None:
            self.presence.set_selected_profile(self._raw_profiles.get(selected_profile.id))
        elif self._profiles:
            self.presence.set_selected_profile(self._raw_profiles.get(self._profiles[0].id))
        artwork = (
            selected_profile.artwork
            if selected_profile is not None
            else (self._profiles[0].artwork if self._profiles else ASSETS_DIR / "version-art" / "java-edition.webp")
        )
        self._background_images = ContentImages(self.services, self, priority=1)
        self._background_images.set_visible(True)
        self.background = ArtworkBackground(artwork, images=self._background_images)
        appearance = theme.GlassAppearance.from_settings(data.settings)
        theme.set_border_width(appearance.border_width)
        theme.set_corner_scale(appearance.corner_scale)
        self.background.set_appearance(appearance)
        self.setCentralWidget(self.background)
        layout = QVBoxLayout(self.background)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.title_bar = TitleBar(self)
        self.title_bar.navigation_requested.connect(self.navigate)
        layout.addWidget(self.title_bar)
        self.side_rail = SideRail()
        self.side_rail.navigation_requested.connect(self.navigate)
        self.side_rail.back_requested.connect(self._go_back)
        self.pages = QStackedWidget()
        self.pages.setProperty("dialogPageHost", True)
        self.pages.currentChanged.connect(lambda _index: self._sync_back_button())
        content_container = _ContentBackdrop(self.background)
        self._content_container = content_container
        content_layout = QVBoxLayout(content_container)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(self.pages, 1)
        body_layout = QHBoxLayout()
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        body_layout.addWidget(self.side_rail)
        body_layout.addWidget(content_container, 1)
        layout.addLayout(body_layout, 1)
        self.home = HomePage(
            self._profiles,
            self._colors,
            selected_id=selected_id,
            images=ContentImages(self.services, self),
        )
        self.pages.addWidget(self.home)
        self._chrome_join = ChromeJoin(content_container, self.background.appearance)
        self._chrome_border = ChromeBorderOverlay(self.background)
        self.progress_host = ProgressHost(content_container)
        self.progress_host.set_legacy_bar_enabled(bool(data.settings.get("legacy_progress_bar", False)))
        self.progress_host.operations_changed.connect(self.title_bar.progress_button.set_operations)
        self.title_bar.progress_button.cancel_requested.connect(self._cancel_operation)
        self.title_bar.account_button.account_switched.connect(self._on_titlebar_account_switched)
        self.title_bar.account_button.manage_requested.connect(self._open_accounts)
        self.progress_host.cancel_requested.connect(self._cancel_operation)
        self.progress_host.bottom_inset_changed.connect(self.background.set_bottom_inset)
        self.toasts = ToastHost(self.background, self._colors["btn_primary"])
        self.notification_sidebar = NotificationSidebar(content_container, self._colors["btn_primary"])
        self.toasts.history_changed.connect(self._on_notifications_history_changed)
        self.notification_sidebar.clear_requested.connect(self.toasts.clear_history)
        self.notification_sidebar.opened_changed.connect(self.title_bar.notification_button.set_open)
        self.title_bar.notification_button.clicked.connect(self.notification_sidebar.toggle)
        self._chrome_border.raise_()
        self.toasts.raise_()
        self.progress_host.bottom_inset_changed.connect(
            lambda inset: self.toasts.set_bottom_offset(inset + min(inset, 8))
        )
        self.updater = UpdateController(
            self.services,
            parent_widget=lambda: self,
            notify=self.notify,
            busy=lambda: self._launch_token is not None,
            close_window=self.close,
            accent=self._colors["btn_primary"],
        )
        self.updater.state_changed.connect(self._on_updater_state_changed)
        self.updater.progress_changed.connect(self._update_progress_changed)
        self.updater.ready_to_restart.connect(self._open_update_ready_page)
        self.launch_progress.connect(self.home.set_operation)
        self.home.operation_changed.connect(self._home_progress_changed)
        self.home.profile_selected.connect(self._selected_profile_changed)
        self.home.library_requested.connect(lambda: self.navigate("installations"))
        self.home.launch_requested.connect(self._launch_profile)
        self.home.cancel_requested.connect(self._cancel_launch)
        self.home.folder_requested.connect(self._open_profile_folder)
        self.home.create_requested.connect(self._open_create_profile)
        self.home.edit_requested.connect(self._open_edit_profile)
        self.home.action_requested.connect(self._library_action)
        self.home.account_requested.connect(self._open_accounts)
        self.home.logs_requested.connect(self._show_logs)
        from wisc.ui.friend_sync import FriendSync
        self.friend_sync = FriendSync(self.services, self)
        self.friend_sync.badge.connect(self.side_rail.buttons["friends"].set_badge)
        self._install_shortcuts()
        self._refresh_home_account()
        self.apply_theme(data.theme_name)
        self._home_ready = True
        self.updater.startup()
        if not self._explicit_preview:
            self.background.installEventFilter(self)
            self._start_background_maintenance()
        if self._intro is not None:
            self._intro.raise_()
            self._intro.setFocus()

    @property
    def profile_editor(self):
        if self._profile_editor is None:
            from wisc.ui.profile_dialog import ProfileEditorPage
            self._profile_editor = ProfileEditorPage(self.services, self._colors, self)
            self._profile_editor.back_requested.connect(self._close_profile_editor)
            self._profile_editor.profile_saved.connect(self._on_profile_saved)
            self.pages.addWidget(self._profile_editor)
        return self._profile_editor

    @property
    def library(self):
        if self._library is None:
            from wisc.ui.library import LibraryPage
            self._library = LibraryPage(self._profiles, self._colors, runner=self.services)
            self._library.profile_selected.connect(self.home.select_profile)
            self._library.action_requested.connect(self._library_action)
            self._library.create_requested.connect(self.home.create_requested.emit)
            if self.home.selected_profile is not None:
                self._library.set_selected(self.home.selected_profile.id)
            self._library.set_profile_actions_enabled(self._profile_mutation_blocked_reason() is None)
            self.pages.addWidget(self._library)
        return self._library

    @property
    @performance.timed("skins.build_page")
    def skins(self):
        if self._skins is None:
            from wisc.ui.skins import SkinsPage
            self._skins = SkinsPage(self.services, self._colors, settings=self._settings)
            self._skins.progress_changed.connect(self._skin_progress_changed)
            self._skins.cosmetics_changed.connect(lambda _aid: self._refresh_home_account())
            self._skins.accounts_requested.connect(self._open_accounts)
            self.pages.addWidget(self._skins)
        return self._skins

    @property
    def friends(self):
        if self._friends is None:
            from wisc.ui.friends import FriendsPage
            self._friends = FriendsPage(self.friend_sync, self._colors)
            self._friends.accounts_requested.connect(self._open_accounts)
            self.pages.addWidget(self._friends)
        return self._friends

    def _curseforge_client(self) -> CurseForgeClient:
        if self._curseforge is None:
            from wisc.mods.curseforge import CurseForgeClient
            self._curseforge = CurseForgeClient()
        return self._curseforge

    @property
    def mods(self):
        if self._mods is None:
            from wisc.mods.platform import ModPlatformClient
            from wisc.ui.mods import ModsPage
            self._mods = ModsPage(self.services, self._colors,
                                  selected_profile=lambda: getattr(self.home.selected_profile, "id", None),
                                  client=ModPlatformClient(curseforge=self._curseforge_client()),
                                  layout_mode=str(self._settings.get("mods_layout", "cards")))
            self._mods.progress_changed.connect(self._content_progress_changed)
            self._mods.loading_changed.connect(self._content_loading_changed)
            self._mods.pack_installed.connect(self._reload_profiles)
            self._mods.body.currentChanged.connect(lambda _index: self._sync_back_button())
            if self._requested_mod_profile is not None:
                self._mods.enter(self._requested_mod_profile)
                self._requested_mod_profile = None
            self.pages.addWidget(self._mods)
        return self._mods

    def _cancel_operation(self, source: str) -> None:
        if source == "content" and self._mods is not None:
            self._mods.cancel_operation()
        elif source == "home":
            self.home.cancel_requested.emit()
        elif source == "update" and self.updater is not None:
            self.updater.cancel_download()

    def _on_notifications_history_changed(self, entries: list) -> None:
        self.notification_sidebar.set_notifications(entries)
        self.title_bar.notification_button.set_unread(bool(entries) and not self.notification_sidebar.is_opened())

    def notify(self, message: str, kind: str = "info", title: str | None = None) -> None:
        if self.toasts is not None:
            self.toasts.show_toast(message, kind, title)
        elif self._home_ready:
            self.home.show_notice(message)

    def _ensure_logs_window(self) -> GameLogsWindow:
        if self._logs_window is None:
            self._logs_window = GameLogsWindow(
                accent=self._colors["btn_primary"],
                on_notify=self.notify,
                on_export_bundle=self._export_diagnostic_bundle,
            )
            if self._pending_crash_summary is not None:
                self._logs_window.set_crash_summary(*self._pending_crash_summary)
        return self._logs_window

    def _export_diagnostic_bundle(self) -> None:
        from wisc.services import crash, launcher

        ctx = dict(self._last_launch_context)
        game_dir = ctx.get("game_dir") or launcher.minecraft_directory
        default_name = f"wisc-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        parent = self._logs_window if self._logs_window is not None else self
        selected, _ = QFileDialog.getSaveFileName(
            parent,
            "Export Diagnostic Bundle",
            str(Path.home() / default_name),
            "ZIP Archives (*.zip)",
        )
        if not selected:
            return
        try:
            bundle_path = crash.build_diagnostic_bundle(
                selected,
                game_dir=game_dir,
                minecraft_dir=launcher.minecraft_directory,
                session_log_path=ctx.get("session_log_path"),
                profile=ctx.get("profile") if isinstance(ctx.get("profile"), dict) else None,
                settings=ctx.get("settings") if isinstance(ctx.get("settings"), dict) else None,
                return_code=ctx.get("return_code") if isinstance(ctx.get("return_code"), int) else None,
                sensitive_values=tuple(ctx.get("sensitive_values") or ()),
            )
        except Exception as error:
            self.notify(f"Could not export diagnostic bundle: {error}", "error", "Export Failed")
            return
        self.notify(f"Saved redacted diagnostic bundle to {bundle_path.name}.", "success", "Diagnostics Exported")

    def _show_logs(self) -> None:
        win = self._ensure_logs_window()
        win.show()
        win.raise_()
        win.activateWindow()

    def _append_log_line(self, line: str, sensitive_values: tuple) -> None:
        self._ensure_logs_window().append_line(line, sensitive_values)

    def _on_game_exited(self, return_code: int, profile_name: str) -> None:
        self._game_running = False
        self.home.set_running(False)
        if self._logs_window is not None:
            self._logs_window.set_running(False)
        if self.presence is not None:
            self.presence.game_finished()
        if not self._closing:
            from wisc.core.storage import load_settings
            if load_settings().get("launch_action", "Hide launcher") == "Hide launcher":
                self.showNormal()
                self.raise_()
                self.activateWindow()
            if return_code != 0:
                from wisc.services import crash, launcher

                self._last_launch_context["return_code"] = return_code
                ctx = self._last_launch_context
                diagnosis = crash.analyze_crash(
                    ctx.get("game_dir") or launcher.minecraft_directory,
                    minecraft_dir=launcher.minecraft_directory,
                    session_log_path=ctx.get("session_log_path"),
                    log_tail=ctx.get("log_tail"),
                    return_code=return_code,
                    sensitive_values=tuple(ctx.get("sensitive_values") or ()),
                )
                title, message = crash.format_crash_notice(diagnosis, profile_name, return_code)
                self._pending_crash_summary = (title, message)
                if self._logs_window is not None:
                    self._logs_window.set_crash_summary(title, message)
                self.home.show_notice(message)
                self.notify(message, "error", title)

    def _start_background_maintenance(self) -> None:
        from wisc.services import instances, launcher, skins

        def refresh_client() -> None:
            from wisc.core.storage import load_installations
            from wisc.services.client import prefetch_client_assets
            prefetch_client_assets(load_installations(), launcher.minecraft_directory)

        self.services.submit(refresh_client, lambda _result: None, lambda _error: None)
        self.services.submit(skins.prune_skin_cache, lambda _n: None, lambda _e: None)

        def sync_initial():
            changed = instances.sync_local_installations()
            stamp = instances.installation_sources_stamp(launcher.minecraft_directory)
            return changed, stamp

        def on_synced(res) -> None:
            changed, stamp = res
            self._external_sources_stamp = stamp
            if changed and not self._closing:
                self._reload_profiles()
                self.notify("Your library is synced with local Minecraft installations.", "info", "Library updated")
            if not self._closing:
                self._external_sync_timer.start()

        self.services.submit(sync_initial, on_synced, lambda _e: None)

    def _sync_startup_wisc_account(self) -> None:
        if self._closing:
            return

        from wisc.core.storage import get_active_account, get_wisc_account

        def sync_active() -> tuple[str, bool, str] | None:
            account = get_active_account()
            if account.get("type") != "wisc" or account.get("wisc_session_issue"):
                return None
            from wisc.services import wisc_auth

            account_id = str(account["id"])
            try:
                synced = wisc_auth.ensure_wisc_session_for_launch(account, online_available=True)
            except (wisc_auth.WiscDeviceRevokedError, wisc_auth.WiscAccountBannedError,
                    wisc_auth.WiscSessionExpiredError) as error:
                return account_id, False, error.session_issue
            profile_changed = synced.get("synced") and any(
                synced.get(field) != account.get(field) for field in ("username", "skin_model", "badges")
            )
            return account_id, bool(profile_changed), ""

        def apply_sync(result: tuple[str, bool, str] | None) -> None:
            if self._closing or result is None:
                return
            account_id, profile_changed, issue = result
            if self._options is not None and hasattr(self._options, "_accounts_box"):
                self._options._refresh_accounts_list()
            if (profile_changed or issue) and get_active_account().get("id") == account_id:
                self._refresh_home_account()
            if issue not in ("DEVICE_REVOKED", "ACCOUNT_BANNED"):
                return
            saved = get_wisc_account(account_id)
            if saved is None or saved.get("wisc_session_issue") != issue:
                return
            username = saved["username"]
            if issue == "DEVICE_REVOKED":
                self.notify(
                    f"This PC was signed out of @{username} remotely. Sign in again in Settings → Accounts.",
                    "warning", "Wisc Account",
                )
            else:
                self.notify(f"Your Wisc account @{username} was suspended.", "warning", "Wisc Account")

        self.services.submit(sync_active, apply_sync, lambda _error: None)

    def _poll_external_profiles(self) -> None:
        if self._closing or self._launch_token is not None or self._external_sync_token is not None:
            return
        from wisc.services import instances, launcher

        def check_sync():
            stamp = instances.installation_sources_stamp(launcher.minecraft_directory)
            if stamp == self._external_sources_stamp:
                return False, stamp
            changed = instances.sync_local_installations()
            return changed, stamp

        def on_done(res) -> None:
            self._external_sync_token = None
            changed, stamp = res
            self._external_sources_stamp = stamp
            if changed and not self._closing:
                self._reload_profiles()
                self.notify("Your library is synced with local Minecraft installations.", "info", "Library updated")

        self._external_sync_token = self.services.submit(
            check_sync,
            on_done,
            lambda _e: setattr(self, "_external_sync_token", None),
        )

    def _shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        if getattr(self, "_tab_reveal", None) is not None:
            self._tab_reveal.stop()
        if self._intro is not None:
            self._intro.shutdown()
        self.services.cancel(self._startup_token)
        self._startup_token = None
        self.services.cancel(self._external_sync_token)
        self._external_sync_token = None
        if self._launch_cancel is not None:
            self._launch_cancel.set()
            from wisc.services import launcher
            launcher.abort_cancellable_downloads()
        if self._launch_token is not None:
            self.services.cancel(self._launch_token)
            self._launch_token = None
        self._external_sync_timer.stop()
        self._library_preload.stop()
        for token in self._preparations.values():
            self.services.cancel(token)
        self._preparations.clear()
        if self._logs_window is not None:
            self._logs_window.close()
            self._logs_window.deleteLater()
            self._logs_window = None
        try:
            from wisc.services import launcher as _launcher_service

            _launcher_service.set_log_listener(None)
        except Exception:
            pass
        if self._mods is not None:
            self._mods.shutdown()
        if self._skins is not None:
            self._skins.shutdown()
        if hasattr(self, "friend_sync"):
            self.friend_sync.stop()
        if self._options is not None:
            self._options.shutdown()
        if self.updater is not None and not self.updater.applying:
            self.updater.stop()
        if self.toasts is not None:
            self.toasts.clear()
        if self.presence is not None:
            self.presence.stop()
        self.services.close()

    @property
    def options(self):
        if self._options is None:
            from wisc.ui.options import OptionsPage
            self._options = OptionsPage(
                self.services,
                self._colors,
                updater=self.updater,
                progress=self._report_options_progress,
                curseforge=self._curseforge_client(),
                settings=self._settings,
            )
            self._options.theme_requested.connect(self.apply_theme)
            self._options.accounts_changed.connect(self._refresh_home_account)
            self._options.settings_changed.connect(self._on_settings_changed)
            self._options.curseforge_key_changed.connect(self._on_curseforge_key_changed)
            self._options.stack.currentChanged.connect(lambda _index: self._sync_back_button())
            if self.updater is not None:
                self._sync_update_badges(self.updater.phase)
            self.pages.addWidget(self._options)
        return self._options

    def _on_curseforge_key_changed(self) -> None:
        if self._mods is not None:
            self._mods.invalidate_curseforge()

    def _on_settings_changed(self, settings: dict) -> None:
        self._settings = settings
        SmoothScrollFilter.set_scroll_distance(settings.get("scroll_distance"))
        self.progress_host.set_legacy_bar_enabled(bool(settings.get("legacy_progress_bar", False)))
        appearance = theme.GlassAppearance.from_settings(settings)
        border_changed = appearance.border_width != theme.BORDER_WIDTH
        corner_changed = appearance.corner_scale != theme.CORNER_SCALE
        if border_changed or corner_changed:
            theme.set_border_width(appearance.border_width)
            theme.set_corner_scale(appearance.corner_scale)
            self.setStyleSheet(stylesheet(self._colors))
            self.home.sync_appearance()
        if self._home_ready and appearance != self.background.appearance:
            self.background.set_appearance(appearance)
            self._chrome_join.apply_appearance(appearance)
            self._chrome_border.update()
            self.title_bar.sync_appearance()
            self.notification_sidebar.sync_appearance()
            if border_changed or corner_changed:
                self.update()
            if appearance.reduce_motion:
                self._tab_reveal.stop()
                self.progress_host.finish_transition()
                self._content_container._home_gradient_anim.stop()
                goal = float(self._current_page == "home")
                self._content_container._on_home_gradient_step(goal)
        if self.presence is not None:
            self.presence.set_enabled(bool(settings.get("discord_rpc", True)))
            self.presence.set_options(
                show_skin=bool(settings.get("discord_rpc_show_skin", True)),
                show_details=bool(settings.get("discord_rpc_show_details", True)),
                show_buttons=bool(settings.get("discord_rpc_show_buttons", True)),
            )
        if self._skins is not None:
            self._skins.apply_settings(settings)

    def _install_shortcuts(self) -> None:
        """Bind the launcher's global keyboard shortcuts once Home exists."""
        for index, page in enumerate(("home", "installations", "skins", "mods", "options", "friends"), start=1):
            sequence = QKeySequence(f"Ctrl+{index}")
            shortcut = QShortcut(sequence, self)
            button = self.side_rail.buttons[page]
            button.setToolTip(f"{button.accessibleName()}  ({sequence.toString(QKeySequence.SequenceFormat.NativeText)})")
            shortcut.activated.connect(lambda target=page: self.navigate(target))
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._focus_search)
        QShortcut(QKeySequence("Ctrl+L"), self).activated.connect(self._show_logs)

    def _focus_search(self) -> None:
        if self._current_page == "friends":
            if self._friends is None:
                self._focus_search_page = "friends"
            else:
                self._friends.focus_search()
            return
        target = "mods" if self._current_page == "mods" else "installations"
        widget = self._mods if target == "mods" else self._library
        if widget is not None and self.pages.currentWidget() is widget:
            widget.focus_search()
        else:
            self._focus_search_page = target
            self.navigate(target)

    def _report_options_progress(self, label: str | None, value: int | None = None) -> None:
        if label:
            self.progress_host.set_operation(
                "options-java",
                label,
                None if value is None else value * 10,
                cancelable=False,
                priority=60,
            )
        else:
            self.progress_host.set_operation("options-java", None)

    def _apply_page_backdrop(self, page: str) -> None:
        # Transition smoothly when crossing between Home and secondary pages.
        target_frosted = page != "home"
        crossing_home = self.background._frosted != target_frosted
        self.background.set_frosted(target_frosted, animate=crossing_home)
        if hasattr(self, "_content_container"):
            self._content_container.set_home_gradient(page == "home", animate=crossing_home)

    def _performance_buffers(self) -> dict[str, int]:
        buffers = {}
        if images := getattr(self.services, "_image_store", None):
            buffers["image_cache"] = images.bytes
            buffers["mods_image_cache"] = images.mod_bytes
            buffers["mods_banner_preview_cache"] = images.warm_banner_bytes
            buffers["image_downloads_waiting_to_decode"] = sum(
                len(images.requests[key].payload or b"") for key in images.queue
            )
        if text := getattr(self.services, "_content_text_renderer", None):
            buffers["text_cache"] = text._cache_bytes
        if self._library is not None:
            buffers["library_cards"] = self._library.scroll.delegate._bytes
        thumbnail = getattr(self.services, "_skin_thumbnail", (None, None))[1]
        if thumbnail is not None:
            buffers["skin_preview_thumbnail"] = thumbnail.width() * thumbnail.height() * 4
        if self._skins is not None:
            frame = self._skins.preview._frame
            buffers["skin_preview_frame"] = 0 if frame is thumbnail else frame.width() * frame.height() * 4
        if gl := getattr(QApplication.instance(), "_wisc_gl_service", None):
            buffers["gl_framebuffers_estimated"] = gl.framebuffer_bytes
        if self._home_ready:
            background = self.background
            artwork_frames = (*background._frames.values(), *background._artwork_prev_frames.values())
            buffers["composed_artwork"] = sum(frame.width() * frame.height() * 4 for frame in artwork_frames)
            buffers["tab_reveal"] = self._tab_reveal.buffer_bytes
            if gradient := self._content_container._cache:
                buffers["home_gradient"] = gradient.sizeInBytes()
        return buffers

    def _paint_tab_backdrop(self, painter: QPainter) -> None:
        painter.save()
        painter.translate(-self.pages.mapTo(self.background, QPoint()))
        self.background.paint_current_artwork(painter)
        painter.restore()
        painter.save()
        painter.translate(-self.pages.mapTo(self._content_container, QPoint()))
        self._content_container.paint_home_gradient(painter)
        painter.restore()

    def _show_page(self, page: str, target: QWidget) -> None:
        self._apply_page_backdrop(page)
        if target is self._mods and self._pack_request is not None:
            choice, source = self._pack_request
            self._pack_request = None
            self._mods.enter_modpacks(source, packwiz=choice == "packwiz")
        self.pages.setCurrentWidget(target)
        self._tab_reveal.raise_overlay()
        loading = target is self._loading_page
        performance.mark("navigation.visible", page=page, loading=loading)
        if not loading and self._focus_search_page == page:
            self._focus_search_page = None
            target.focus_search()

    def _show_loading_page(self, page: str, title: str) -> None:
        if self._loading_page is None:
            self._loading_page = _TabLoadingPage()
            self._loading_page.painted.connect(self._loading_page_painted, Qt.ConnectionType.QueuedConnection)
            self.pages.addWidget(self._loading_page)
        self._loading_ticket += 1
        self._loading_painted = False
        mode = str(self._settings.get("mods_layout", "cards")) if page == "mods" else "tiles"
        self._loading_page.begin(title, mode, self._loading_ticket)
        self._show_page(page, self._loading_page)

    @performance.timed("navigation.request")
    def navigate(self, page: str) -> None:
        if self._closing or not self._home_ready:
            return
        if page != "home" and page not in _TAB_PAGES:
            self.page_requested.emit(page)
            return
        if page == self._current_page and self.pages.currentWidget() not in (
            self._loading_page, self._profile_editor, self._update_ready_page
        ):
            return
        self._current_page = page
        if self._focus_search_page != page:
            self._focus_search_page = None
        if page != "options":
            self._pending_options_subpage = None
        if page != "mods":
            self._requested_mod_profile = None
            self._pack_request = None
        performance.action("page." + page)
        if page == "home":
            widget = self.home
        else:
            attribute, title = _TAB_PAGES[page]
            widget = getattr(self, "_" + attribute)
            if widget is None and attribute not in self._prepared_modules and page not in self._preparations:
                self._start_preparation(page, attribute)
        self._tab_reveal.reveal(
            self.pages, origin=self._nav_origin(page, self.pages), backdrop=self._paint_tab_backdrop,
        )
        if self.presence is not None:
            self.presence.set_page("settings" if page == "options" else ("library" if page == "installations" else page))
        self.title_bar.set_current_page(page)
        self.side_rail.set_current_page(page, animate=not self.background.appearance.reduce_motion)
        self.progress_host.set_operation("navigation", None)
        if widget is not None:
            self._show_page(page, widget)
            if page == "home":
                self._refresh_home_account()
        else:
            self._show_loading_page(page, title)

    def _nav_origin(self, page: str, target_widget: QWidget) -> QPoint | None:
        button = self.side_rail.buttons.get(page)
        if button is None or button.width() <= 0 or button.height() <= 0:
            return None
        global_pos = button.mapToGlobal(QPoint(button.width() // 2, button.height() // 2))
        return target_widget.mapFromGlobal(global_pos)

    def _is_main_page(self) -> bool:
        current = self.pages.currentWidget()
        if current is None or current is self._loading_page:
            return True
        if current is self._profile_editor or current is self._update_ready_page:
            return False
        if self._mods is not None and current is self._mods:
            return not self._mods.is_details_open()
        if self._options is not None and current is self._options:
            return self._options.is_root_page()
        return True

    def _sync_back_button(self) -> None:
        if hasattr(self, "side_rail"):
            self.side_rail.set_back_visible(not self._is_main_page())

    def _go_back(self) -> None:
        if self._closing:
            return
        current = self.pages.currentWidget()
        if current is self._profile_editor:
            self._close_profile_editor()
            return
        if current is self._update_ready_page:
            self._close_update_ready_page()
            return
        if self._mods is not None and current is self._mods and self._mods.is_details_open():
            self._mods.close_details()
            return
        if self._options is not None and current is self._options and not self._options.is_root_page():
            self._options.go_back()
            return

    def _start_preparation(self, page: str, attribute: str) -> None:
        def ready(_module) -> None:
            self._preparations.pop(page, None)
            self._prepared_modules.add(attribute)
            self._finish_loading_page(page)

        def failed(error: Exception) -> None:
            self._preparations.pop(page, None)
            self._page_loading_failed(page, error)

        # Imports prepare Python code on a worker; QWidget creation stays on Qt's thread.
        self._preparations[page] = self.services.submit(
            lambda: importlib.import_module("wisc.ui." + attribute), ready, failed, foreground=True,
        )

    def _loading_page_painted(self, ticket: int) -> None:
        if self._closing or ticket != self._loading_ticket or self.pages.currentWidget() is not self._loading_page:
            return
        self._loading_painted = True
        performance.mark("navigation.skeleton_painted", page=self._current_page)
        self._finish_loading_page(self._current_page)

    def _finish_loading_page(self, page: str) -> None:
        if (self._closing or self._current_page != page or not self._loading_painted
                or self.pages.currentWidget() is not self._loading_page):
            return
        attribute = _TAB_PAGES[page][0]
        if attribute not in self._prepared_modules:
            return
        self._loading_painted = False
        try:
            widget = self._build_tab(attribute)
            self._show_page(page, widget)
            if page == "options" and self._pending_options_subpage:
                subpage, self._pending_options_subpage = self._pending_options_subpage, None
                widget.show_subpage(subpage, animate=False)
        except Exception as error:
            self._page_loading_failed(page, error)

    @performance.timed("navigation.build_page")
    def _build_tab(self, attribute: str) -> QWidget:
        return getattr(self, attribute)

    def _page_loading_failed(self, page: str, error: Exception) -> None:
        if not self._closing and self._current_page == page and self.pages.currentWidget() is self._loading_page:
            performance.mark("navigation.failed", page=page, error=type(error).__name__)
            self._loading_painted = False
            self._loading_page.fail()

    def _warm_library_modules(self) -> None:
        if not self._closing and self._library is None and "library" not in self._prepared_modules and "installations" not in self._preparations:
            self._start_preparation("installations", "library")

    @performance.timed("home.refresh_account")
    def _refresh_home_account(self) -> None:
        from wisc.core.storage import get_active_account

        account = get_active_account()
        self._account_refresh_generation += 1
        if not self._explicit_preview:
            self.friend_sync.account_changed(account)
        if self._skins is not None:
            self._skins.account_changed(account)
        generation = self._account_refresh_generation
        username = str(account.get("username") or "Player")
        acc_type = str(account.get("type") or "offline")
        skin_path: Path | None = None
        try:
            from wisc.services.skins import (
                fetch_ely_skin,
                fetch_microsoft_skin,
                get_account_presence_avatar_bytes,
                get_skins_dir,
                get_wisc_skin_path,
                load_active_skin_choice,
            )

            def is_current() -> bool:
                return not self._closing and self._account_refresh_generation == generation

            def _sync_presence(acc: dict = account, name: str = username) -> None:
                if not is_current() or self.presence is None:
                    return
                self.services.submit(
                    lambda a=acc: get_account_presence_avatar_bytes(a),
                    lambda face, n=name: self.presence.set_player(n, face) if is_current() and self.presence is not None else None,
                    lambda _err: None,
                )

            if acc_type == "ely":
                clean = username.strip().lower()
                ely_cache = get_skins_dir() / f"ely_{clean}.png"
                if ely_cache.is_file():
                    skin_path = ely_cache
                elif clean:
                    def _on_ely_fetched(_res, u=username, p=ely_cache, a=account):
                        if is_current() and p.is_file():
                            self.title_bar.account_button.set_account(u, p)
                            self.home.set_account(u, p)
                            _sync_presence(a, u)

                    self.services.submit(
                        lambda u=username: fetch_ely_skin(u),
                        _on_ely_fetched,
                        lambda _err: None,
                    )
            elif acc_type == "wisc":
                skin_path = get_wisc_skin_path(account)
            else:
                choice = load_active_skin_choice()
                custom = str(choice.get("custom_path") or "").strip()
                if custom and Path(custom).is_file():
                    skin_path = Path(custom)
                elif acc_type == "microsoft":
                    clean = username.strip().lower()
                    ms_cache = get_skins_dir() / f"ms_{clean}.png"
                    if ms_cache.is_file():
                        skin_path = ms_cache
                    elif clean:
                        def _on_ms_fetched(_res, u=username, p=ms_cache, a=account):
                            if is_current() and p.is_file():
                                self.title_bar.account_button.set_account(u, p)
                                self.home.set_account(u, p)
                                _sync_presence(a, u)

                        self.services.submit(
                            lambda u=username: fetch_microsoft_skin(u),
                            _on_ms_fetched,
                            lambda _err: None,
                        )
                elif choice.get("model") == "slim":
                    slim = ASSETS_DIR / "skins" / "default_alex.png"
                    if slim.is_file():
                        skin_path = slim
            _sync_presence(account, username)
        except Exception:
            pass
        self.title_bar.account_button.set_account(username, skin_path)
        self.home.set_account(username, skin_path)

    def _on_titlebar_account_switched(self, _account_id: str) -> None:
        self._refresh_home_account()
        if self._options is not None and hasattr(self._options, "_accounts_box"):
            self._options._refresh_accounts_list()

    def _open_accounts(self) -> None:
        if self._options is not None:
            self.navigate("options")
            self._options.show_subpage("options_accounts")
        else:
            self._pending_options_subpage = "options_accounts"
            self.navigate("options")

    def _open_profile_folder(self, profile_id: str) -> None:
        from wisc.services import launcher

        raw = self._raw_profiles.get(profile_id)
        folder = launcher.get_profile_game_directory(raw) if raw else Path(launcher.minecraft_directory)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    def _cancel_launch(self) -> None:
        if self._launch_cancel is not None:
            self._launch_cancel.set()
            from wisc.services import launcher
            launcher.abort_cancellable_downloads()
        if self._launch_token is not None or self._game_running:
            self.services.cancel(self._launch_token)
            self._launch_token = None
        self.home.set_operation(None)
        self.home.set_running(False)

    def _launch_profile(self, profile_id: str) -> None:
        if self.updater is not None and self.updater.applying:
            self.notify("Wait for the launcher update to finish before launching Minecraft.", "warning", "Updates")
            return
        if self._launch_token is not None or self._game_running:
            return
        raw = self._raw_profiles.get(profile_id)
        if raw is None:
            self.home.show_notice("Create or select a saved installation to launch.")
            return
        from wisc.core.storage import get_active_account, load_settings
        from wisc.services import launcher

        settings = load_settings()
        account = get_active_account()
        username = str(account.get("username") or "Player").strip() or "Player"
        if not re.fullmatch(r"[A-Za-z0-9_]{1,16}", username):
            self.notify("Your username must contain 1\u201316 letters, numbers, or underscores.", "warning", "Invalid username")
            return

        selected_home = self.home.selected_profile
        is_downloading = bool(selected_home and not selected_home.installed)
        if self.presence is not None:
            self.presence.prepare_game(raw, installing=is_downloading)

        cancel_event = threading.Event()
        self._launch_cancel = cancel_event
        progress_state = {"max": 100, "status": "Preparing launch..."}
        self.home.set_operation("Preparing launch...", None)

        def emit_progress() -> None:
            maximum = max(1, int(progress_state["max"] or 100))
            current = progress_state.get("current")
            pct = None if current is None else max(0, min(100, int(current * 100 / maximum)))
            self.launch_progress.emit(progress_state["status"], pct)

        callback = {
            "setStatus": lambda text: (progress_state.update({"status": str(text)}), emit_progress()),
            "setMax": lambda val: (progress_state.update({"max": int(val) or 100}), emit_progress()),
            "setProgress": lambda val: (progress_state.update({"current": int(val)}), emit_progress()),
        }

        def _run_launch_sync():
            import asyncio
            from wisc.services import instances

            async def _run_launch():
                online_available = await asyncio.to_thread(instances.check_internet_connection)
                if online_available and account.get("type") == "ely":
                    full_acc = await asyncio.to_thread(get_active_account, include_credentials=True)
                    if not full_acc.get("access_token"):
                        raise RuntimeError("Sign in again to launch Minecraft with your Ely.by account.")
                return await launcher.start_game(
                    raw,
                    username,
                    online_available,
                    callback,
                    settings=settings,
                    cancel_event=cancel_event,
                )

            return asyncio.run(_run_launch())

        def on_done(result) -> None:
            self._launch_token = None
            self._launch_cancel = None
            self.home.set_operation(None)
            process, log_file = result
            self._game_running = True
            self.home.set_running(True)
            profile_name = str(raw.get("name") or "Minecraft")
            self.home.show_notice(f"Started {profile_name}.")
            profile_id = str(raw.get("id", ""))
            self.home.set_installed(profile_id, True)
            self.home.update_played(profile_id, time.time())

            def _mark_played() -> bool:
                from wisc.core.storage import mark_profile_played

                return mark_profile_played(profile_id)

            self.services.submit(_mark_played, lambda _result: None, lambda _error: None)
            if self._logs_window is not None:
                self._logs_window.set_running(True)
            if self.presence is not None:
                player_info = getattr(process, "wisc_presence_player", None) or {}
                self.presence.game_started(
                    raw,
                    player_name=player_info.get("username", username),
                    face_png=getattr(process, "wisc_presence_face", None),
                    mod_count=getattr(process, "wisc_presence_mod_count", None),
                )
            action = str(settings.get("launch_action", "Hide launcher"))
            if action == "Close launcher":
                self.close()
            elif action == "Hide launcher":
                self.showMinimized()

            sensitive = tuple(getattr(process, "wisc_sensitive_values", ()) or ())
            log_tail: deque[str] = deque(maxlen=250)
            self._pending_crash_summary = None
            self._last_launch_context = {
                "game_dir": getattr(process, "wisc_game_dir", None) or launcher.get_profile_game_directory(raw),
                "session_log_path": getattr(process, "wisc_session_log_path", None),
                "profile": dict(raw),
                "settings": dict(settings),
                "sensitive_values": sensitive,
                "log_tail": log_tail,
            }

            def _wait_game() -> None:
                code = 0
                pending_flush = 0
                last_flush = time.monotonic()
                try:
                    if process.stdout is not None:
                        for line in process.stdout:
                            cleaned_tail = redact_credentials(line.rstrip("\r\n"), sensitive)
                            if cleaned_tail:
                                log_tail.append(cleaned_tail)
                            if log_file is not None and cleaned_tail:
                                try:
                                    log_file.write(cleaned_tail + "\n")
                                    pending_flush += 1
                                    now = time.monotonic()
                                    if pending_flush >= 64 or (now - last_flush) >= 0.25:
                                        log_file.flush()
                                        pending_flush = 0
                                        last_flush = now
                                except Exception:
                                    pass
                            if self._logs_window is not None:
                                self.log_line_received.emit(line, sensitive)
                    code = process.wait()
                except Exception:
                    try:
                        code = process.wait()
                    except Exception:
                        code = 0
                finally:
                    if log_file is not None:
                        try:
                            log_file.flush()
                            log_file.close()
                        except Exception:
                            pass
                    self.game_exited.emit(int(code), profile_name)

            threading.Thread(target=_wait_game, daemon=True).start()

        def on_fail(error: Exception) -> None:
            import traceback
            from wisc.services import launcher

            launcher.append_launcher_log(
                f"Launch failed for {raw.get('name') or 'Minecraft'} ({raw.get('id', '')}): {error}\n"
                + "".join(traceback.format_exception(type(error), error, error.__traceback__))
            )
            self._launch_token = None
            self._launch_cancel = None
            self.home.set_operation(None)
            self.home.set_running(False)
            if self.presence is not None:
                self.presence.game_finished()
            self.home.show_notice(str(error) or "Launch failed.")
            self.notify(str(error) or "Launch failed.", "error", "Launch Failed")

        self._launch_token = self.services.submit(_run_launch_sync, on_done, on_fail)

    def _selected_profile_changed(self, profile: HomeProfile) -> None:
        self.background.set_artwork(profile.artwork)
        if self._library is not None:
            self._library.set_selected(profile.id)
        if self.presence is not None:
            self.presence.set_selected_profile(self._raw_profiles.get(profile.id))
        if self._raw_profiles:
            from wisc.core.storage import load_settings, save_settings
            settings = load_settings()
            if settings.get("last_selected_profile") != profile.id:
                settings["last_selected_profile"] = profile.id
                save_settings(settings)

    def _library_action(self, profile_id: str, action: str) -> None:
        if action == "mods":
            if self._mods is not None:
                self._mods.enter(profile_id)
            else:
                self._requested_mod_profile = profile_id
            self.navigate("mods")
            return
        if action in ("edit", "duplicate", "repair", "delete"):
            if blocked := self._profile_mutation_blocked_reason():
                self.notify(blocked, "info", "Busy")
                return
        if action == "edit":
            self._open_edit_profile(profile_id)
            return
        if action == "duplicate":
            self._duplicate_profile(profile_id)
            return
        if action == "repair":
            self._repair_profile(profile_id)
            return
        if action == "move_up":
            self._move_profile(profile_id, -1)
            return
        if action == "move_down":
            self._move_profile(profile_id, 1)
            return
        if action == "delete":
            self._delete_profile(profile_id)
            return
        self.home.select_profile(profile_id)
        if action in ("home", "play"):
            self.navigate("home")
            if action == "play":
                self.home.launch_requested.emit(profile_id)
        elif action == "folder":
            self.home.folder_requested.emit(profile_id)

    def _reload_profiles(self, select_id: str | None = None) -> None:
        loaded_profiles, raw_by_id = _load_saved_profiles()
        self._profiles = loaded_profiles
        self._raw_profiles = raw_by_id
        self.home.set_profiles(loaded_profiles, selected_id=select_id)
        if self._library is not None:
            self._library.set_profiles(loaded_profiles, selected_id=select_id)

    def _profile_mutation_blocked_reason(self) -> str | None:
        if self._launch_token is not None:
            return "Wait for the current version installation or launch to finish."
        if self._mods is not None and self._mods._busy:
            return "Wait for the current mod installation to finish."
        return None

    def _sync_profile_mutation_controls(self) -> None:
        mods_busy = bool(self._mods is not None and self._mods._busy)
        self.home.set_content_busy(mods_busy)
        if self._library is not None:
            self._library.set_profile_actions_enabled(self._profile_mutation_blocked_reason() is None)

    def _open_create_profile(self) -> None:
        if blocked := self._profile_mutation_blocked_reason():
            self.notify(blocked, "info", "Busy")
            return
        from wisc.ui.profile_dialog import NewInstanceDialog, PackwizDialog, choose_pack_file

        chooser = NewInstanceDialog(self, self._colors)
        accepted = chooser.exec()
        choice = chooser.source
        chooser.deleteLater()
        if not accepted or self._closing:
            return
        if choice in ("browse", "import", "packwiz"):
            source = None
            if choice == "import":
                source = choose_pack_file(self)
                if source is None:
                    return
            elif choice == "packwiz":
                dialog = PackwizDialog(self)
                accepted = dialog.exec()
                source = dialog.source
                dialog.deleteLater()
                if not accepted or source is None:
                    return
            self._pack_request = (choice, source)
            self.navigate("mods")
            return
        self._profile_return_page = self._current_page
        self.background.set_frosted(True)
        self.profile_editor.open_profile(
            None,
            existing_profiles=list(self._raw_profiles.values()),
            wisc_client=choice == "wisc",
        )
        self._tab_reveal.stop()
        self.pages.setCurrentWidget(self.profile_editor)
        self._reveal.reveal(self.profile_editor)

    def _open_edit_profile(self, profile_id: str) -> None:
        if blocked := self._profile_mutation_blocked_reason():
            self.notify(blocked, "info", "Busy")
            return
        raw = self._raw_profiles.get(profile_id)
        if raw is None:
            self.home.show_notice("Preview profiles cannot be edited. Create a new profile instead.")
            return
        self._profile_return_page = self._current_page
        self.background.set_frosted(True)
        self.profile_editor.open_profile(
            raw,
            existing_profiles=list(self._raw_profiles.values()),
        )
        self._tab_reveal.stop()
        self.pages.setCurrentWidget(self.profile_editor)
        self._reveal.reveal(self.profile_editor)

    @property
    def update_ready_page(self):
        if self._update_ready_page is None:
            from wisc.ui.updates import UpdateReadyPage
            self._update_ready_page = UpdateReadyPage(self._colors, self)
            self._update_ready_page.back_requested.connect(self._close_update_ready_page)
            self._update_ready_page.later_requested.connect(self._later_update_ready_page)
            self._update_ready_page.restart_requested.connect(
                lambda: self.updater.apply() if self.updater is not None else None
            )
            self.pages.addWidget(self._update_ready_page)
        return self._update_ready_page

    def _open_update_ready_page(self) -> None:
        if self._closing or self.updater is None:
            return
        if self.pages.currentWidget() is not self._update_ready_page:
            self._update_return_page = self._current_page or "home"
        page = self.update_ready_page
        can_apply = self.updater.service.can_apply() or self.updater.service.mock
        page.set_release(self.updater.release, can_apply=can_apply)
        self.background.set_frosted(True)
        if hasattr(self, "_content_container"):
            self._content_container.set_home_gradient(False)
        self._tab_reveal.stop()
        self.pages.setCurrentWidget(page)
        self._reveal.reveal(page)

    def _close_update_ready_page(self) -> None:
        target = self._update_return_page or "home"
        self.navigate(target)

    def _later_update_ready_page(self) -> None:
        if self.updater is not None:
            self.updater.later()
        self._close_update_ready_page()

    def _close_profile_editor(self) -> None:
        target = self._profile_return_page or "home"
        self.navigate(target)

    def _on_profile_saved(self, record: dict, is_new: bool) -> None:
        self._reload_profiles(record.get("id"))
        self._close_profile_editor()
        name = record.get("name", "Profile")
        self.home.show_notice(f"Created '{name}'." if is_new else f"Saved '{name}'.")

    def _duplicate_profile(self, profile_id: str) -> None:
        raw = self._raw_profiles.get(profile_id)
        if raw is None:
            self.home.show_notice("Preview profiles cannot be duplicated.")
            return
        import uuid
        from wisc.core import storage
        from wisc.services import launcher, profiles as profile_service
        copy_record = dict(raw)
        copy_record["id"] = str(uuid.uuid4())
        copy_record["name"] = f"{raw.get('name', 'Profile')} Copy"
        copy_record.pop("game_directory", None)
        copy_record.pop("instance_name", None)
        try:
            if copy_record.get("is_instance"):
                base = profile_service.instance_folder_name("", copy_record["name"])
                folder_name = base
                suffix = 2
                all_profiles = storage.load_installations()
                while True:
                    try:
                        profile_service.new_instance_directory(
                            launcher.minecraft_directory, folder_name, copy_record["name"], all_profiles,
                        )
                        break
                    except FileExistsError:
                        folder_name = f"{base}_{suffix}"
                        suffix += 1
            else:
                folder_name = ""
            saved = profile_service.save_new_profile(
                copy_record, launcher.minecraft_directory, folder_name, storage,
            )
        except Exception as exc:
            self.home.show_notice(str(exc) or "Could not duplicate profile.")
            return
        self._reload_profiles(saved.get("id"))
        self.home.show_notice(f"Duplicated '{raw.get('name', 'Profile')}'.")

    def _delete_profile(self, profile_id: str) -> None:
        raw = self._raw_profiles.get(profile_id)
        if raw is None:
            self.home.show_notice("Preview profiles cannot be deleted.")
            return
        from wisc.services import instances
        from wisc.ui.profile_dialog import confirm_delete_profile
        name = str(raw.get("name") or "Profile")
        confirmed, delete_files = confirm_delete_profile(
            self, name, bool(raw.get("is_instance")), self._colors,
        )
        if not confirmed:
            return
        try:
            instances.remove_profile_record(profile_id, delete_files=delete_files)
        except Exception as exc:
            self.home.show_notice(str(exc) or "Could not delete profile.")
            return
        self._reload_profiles()
        self.home.show_notice(f"Deleted '{name}'.")

    def _move_profile(self, profile_id: str, delta: int) -> None:
        if not self._raw_profiles:
            return
        ids = [profile.id for profile in self._profiles]
        if profile_id not in ids:
            return
        idx = ids.index(profile_id)
        target_idx = idx + delta
        if target_idx < 0 or target_idx >= len(ids):
            return
        ids[idx], ids[target_idx] = ids[target_idx], ids[idx]
        from wisc.core.storage import save_profile_order
        if save_profile_order(ids):
            self._reload_profiles(select_id=profile_id)
            self.notify("Your profile order has been saved.", "success", "Profiles reordered")

    def _repair_profile(self, profile_id: str) -> None:
        if self._launch_token is not None:
            return
        raw = self._raw_profiles.get(profile_id)
        if raw is None:
            self.notify("Preview profiles cannot be repaired.", "info", "Repair")
            return
        from wisc.services import launcher

        loader = str(raw.get("loader") or "Vanilla").strip()
        mc_ver = str(raw.get("minecraft_version") or raw.get("version_id") or "").strip()
        loader_ver = str(raw.get("loader_version") or "").strip()
        name = str(raw.get("name") or "Profile")
        if not mc_ver:
            self.notify("This profile is missing its Minecraft version.", "error", "Cannot repair profile")
            return

        cancel_event = threading.Event()
        self._launch_cancel = cancel_event
        progress_state = {"max": 100, "status": f"Repairing {name}..."}
        self.home.set_operation(f"Repairing {name}...", None)
        self.notify(f"Repairing and verifying {name}...", "info", "Repair started")

        def emit_progress() -> None:
            maximum = max(1, int(progress_state["max"] or 100))
            current = progress_state.get("current")
            pct = None if current is None else max(0, min(100, int(current * 100 / maximum)))
            self.launch_progress.emit(progress_state["status"], pct)

        def _checked(fn):
            def wrapper(*args):
                if cancel_event.is_set():
                    raise launcher.DownloadCancelled("Repair cancelled.")
                return fn(*args)
            return wrapper

        last_repair_status = {"text": ""}

        def _on_repair_status(text) -> None:
            status_text = str(text)
            if status_text and status_text != last_repair_status["text"]:
                last_repair_status["text"] = status_text
                launcher.append_launcher_log(f"[Repair] {status_text}")
            progress_state.update({"status": status_text})
            emit_progress()

        callback = {
            "setStatus": _checked(_on_repair_status),
            "setMax": _checked(lambda val: (progress_state.update({"max": int(val) or 100}), emit_progress())),
            "setProgress": _checked(lambda val: (progress_state.update({"current": int(val)}), emit_progress())),
        }

        def run_repair():
            import minecraft_launcher_lib
            launcher.append_launcher_log(
                f"Repairing {name} ({profile_id}): loader={loader}, mc={mc_ver}, loader_version={loader_ver}"
            )
            with launcher.cancellable_downloads(cancel_event):
                if loader.lower() == "vanilla":
                    minecraft_launcher_lib.install.install_minecraft_version(
                        mc_ver, launcher.minecraft_directory, callback,
                    )
                else:
                    mod_loader = launcher.get_mod_loader(loader)
                    mod_loader.install(
                        mc_ver,
                        launcher.minecraft_directory,
                        loader_version=loader_ver,
                        callback=callback,
                    )
            launcher.invalidate_installed_versions_cache()

        def on_done(_res) -> None:
            launcher.append_launcher_log(f"Repair completed for {name} ({profile_id}).")
            self._launch_token = None
            self._launch_cancel = None
            self.home.set_operation(None)
            self._reload_profiles(select_id=profile_id)
            self.notify(f"Successfully repaired {name}.", "success", "Repair complete")

        def on_fail(error: Exception) -> None:
            import traceback
            from wisc.services import launcher

            if isinstance(error, launcher.DownloadCancelled):
                launcher.append_launcher_log(f"Repair cancelled for {name} ({profile_id}).")
            else:
                launcher.append_launcher_log(
                    f"Repair failed for {name} ({profile_id}): {error}\n"
                    + "".join(traceback.format_exception(type(error), error, error.__traceback__))
                )
            self._launch_token = None
            self._launch_cancel = None
            self.home.set_operation(None)
            if isinstance(error, launcher.DownloadCancelled):
                self.notify("Repair cancelled.", "info", "Repair")
            else:
                self.notify(str(error) or "Repair failed.", "error", "Repair failed")

        self._launch_token = self.services.submit(run_repair, on_done, on_fail)

    def _sync_update_badges(self, phase: str) -> None:
        has_update = (
            phase in ("available", "downloading", "ready")
            and self.updater is not None
            and self.updater.release is not None
        )
        if hasattr(self, "side_rail"):
            self.side_rail.set_update_badge(has_update)
        if self._options is not None:
            badge = ("Ready" if phase == "ready" else "Update") if has_update else ""
            self._options.set_update_badge(badge)

    def _on_updater_state_changed(self, phase: str, _message: str) -> None:
        self._sync_update_badges(phase)

    def _update_progress_changed(self, label, value, detail) -> None:
        self.progress_host.set_operation(
            "update", label, value, detail=detail or "", cancelable=True, priority=90,
        )

    def _content_progress_changed(self, message: str, current: int, total: int | None, busy: bool) -> None:
        from wisc.ui.content import format_size
        value, detail = None, ""
        if total and total > 0:
            value = current * 1000 // total
            detail = f"{format_size(current)} / {format_size(total)}"
        self.progress_host.set_operation(
            "content", message if busy else None, value, detail=detail,
            cancelable=self._mods is not None and self._mods.can_cancel_operation, priority=100,
        )
        self._sync_profile_mutation_controls()

    def _home_progress_changed(self, label: str | None, progress: int | None) -> None:
        self.progress_host.set_operation(
            "home", label, None if progress is None else progress * 10, cancelable=True, priority=100,
        )
        self._sync_profile_mutation_controls()

    def _skin_progress_changed(self, message: str, busy: bool) -> None:
        self.progress_host.set_operation("skins", message if busy else None)

    def _content_loading_changed(self, loading: bool) -> None:
        self.progress_host.set_operation("content-loading", "Loading content\u2026" if loading else None,
                                         priority=10, show_text=False)

    def apply_theme(self, name: str) -> None:
        colors = get_theme(name)
        self._colors = colors
        palette = dark_palette(colors)
        QApplication.instance().setPalette(palette)
        # QSS restores its saved widget palette when replaced. Install it
        # first so that restoration cannot overwrite the new theme palette.
        self.setStyleSheet(stylesheet(colors))
        self.setPalette(palette)
        # Popup windows and dialogs may hold a palette copied when opened.
        # Refresh those explicit palettes as well as the main window's.
        for widget in self.findChildren(QWidget):
            if widget.isWindow():
                widget.setPalette(palette)
                widget.update()
        self.background.invalidate_frames()
        self.home.apply_theme(colors)
        self.progress_host.apply_theme(colors)
        for secondary in (self._library, self._skins, self._mods, self._friends, self._options, self._profile_editor, self._update_ready_page):
            if secondary is not None:
                secondary.apply_theme(colors)
        self.title_bar.apply_theme(colors)
        self.side_rail.apply_theme(colors)
        if self.toasts is not None:
            self.toasts.set_accent(colors["btn_primary"])
        if hasattr(self, "notification_sidebar"):
            self.notification_sidebar.set_accent(colors["btn_primary"])
        if self.updater is not None:
            self.updater.set_accent(colors["btn_primary"])
        if self._logs_window is not None:
            self._logs_window.set_accent(colors["btn_primary"])
        refresh_themed_icons(self, colors)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._intro_played:
            self._intro_played = True
            self._intro = StartupIntroOverlay(self, home_ready=self._home_ready)
            self._intro.finished.connect(self._dispose_intro)
            if not self._home_ready:
                self._intro.first_painted.connect(
                    self._start_loading_home, Qt.ConnectionType.QueuedConnection,
                )
            self._intro.start()
        if not self._home_ready:
            # Ensure deferred home preparation still starts if the platform delays initial paint.
            QTimer.singleShot(150, self._start_loading_home)
        # Warm the common next tab's code after Home paints, without constructing it.
        if self._home_ready and "library" not in self._prepared_modules:
            self._library_preload.start(75)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Paint and watched is getattr(self, "background", None):
            watched.removeEventFilter(self)
            QTimer.singleShot(0, self._sync_startup_wisc_account)
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        if not self._home_ready:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(theme.SURFACE))
            painter.end()
            return
        super().paintEvent(event)

    def _dispose_intro(self) -> None:
        intro, self._intro = self._intro, None
        if intro is not None:
            intro.deleteLater()
        install_focus_cues().pointer_input()
        performance.mark("startup.interactive")
        if self._home_ready and "library" not in self._prepared_modules:
            self._library_preload.start(75)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        intro = getattr(self, "_intro", None)
        if intro is not None and intro.isVisible():
            intro.setGeometry(self.rect())
        if getattr(self, "toasts", None) is not None:
            self.toasts.reposition()

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        if event.isAccepted():
            self._shutdown()


def _write_crash_log(text: str) -> Path | None:
    try:
        from wisc.core.storage import get_data_dir
        log_path = get_data_dir() / "launcher-errors.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > 512 * 1024:
            backup = log_path.with_suffix(".log.old")
            log_path.replace(backup)
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(f"[{timestamp}]\n{redact_credentials(text).rstrip()}\n\n")
        return log_path
    except Exception:
        return None


def _install_exception_handlers(window_holder: list[QtLauncherWindow | None]) -> None:
    """Keep Qt UI/slot exceptions from aborting the process and log tracebacks."""
    import traceback

    lock = threading.Lock()
    seen: set[tuple[str, str, int]] = set()
    handling = threading.local()

    def _error_key(exc_type, tb) -> tuple[str, str, int]:
        frame = tb
        while frame is not None and frame.tb_next is not None:
            frame = frame.tb_next
        if frame is not None:
            return (exc_type.__name__, frame.tb_frame.f_code.co_filename, frame.tb_lineno)
        return (exc_type.__name__, "", 0)

    def _record_and_notify(exc_type, exc_value, exc_tb, *, source: str) -> Path | None:
        if getattr(handling, "active", False):
            return None
        handling.active = True
        try:
            key = _error_key(exc_type, exc_tb)
            with lock:
                first_time = key not in seen
                if first_time:
                    seen.add(key)
            if not first_time:
                return None
            formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            log_path = _write_crash_log(f"Unhandled {source} exception:\n{formatted}")
            if sys.stderr is not None:
                try:
                    sys.stderr.write(formatted)
                    sys.stderr.flush()
                except Exception:
                    pass
            window = window_holder[0]
            if window is not None and getattr(window, "toasts", None) is not None:
                summary = f"{exc_type.__name__}: {exc_value}".strip(": ")
                if len(summary) > 140:
                    summary = summary[:137] + "..."
                QTimer.singleShot(
                    0,
                    lambda msg=summary: window.notify(msg, "error", "Unexpected launcher error"),
                )
            return log_path
        finally:
            handling.active = False

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        _record_and_notify(exc_type, exc_value, exc_tb, source="UI/main")

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        _record_and_notify(args.exc_type, args.exc_value, args.exc_traceback, source="thread")

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook


def _bring_window_to_front(window: QtLauncherWindow) -> None:
    if window._closing:
        return
    window.raise_()
    window.activateWindow()


def run(started: float | None = None) -> None:
    arguments = []
    smoke_test = False
    for argument in sys.argv:
        if argument == "--smoke-test":
            smoke_test = True
        elif argument == "--perf" or argument.startswith("--perf="):
            from tempfile import gettempdir

            path = argument.partition("=")[2]
            destination = Path(path) if path else Path(gettempdir()) / f"wisc-performance-{os.getpid()}.jsonl"
            performance.current = performance.PerformanceLog(destination, started)
        else:
            arguments.append(argument)
    application = QApplication(arguments)
    recorder = performance.current
    if recorder is not None:
        recorder.attach(application)
    application.setApplicationName("Wisc")
    application.setStyle("Fusion")
    application.setProperty("wiscSmokeTest", smoke_test)
    window_holder: list[QtLauncherWindow | None] = [None]
    _install_exception_handlers(window_holder)
    try:
        window = QtLauncherWindow(defer_startup=True)
        window_holder[0] = window
        if recorder is not None:
            recorder.samples = window._performance_buffers
        window.show()
        _bring_window_to_front(window)
        if sys.platform == "darwin":
            QTimer.singleShot(0, lambda: _bring_window_to_front(window))
    except Exception as error:
        import traceback
        formatted = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        log_path = _write_crash_log(f"Fatal startup error:\n{formatted}")
        if not smoke_test:
            detail = f"\n\nDetails logged to:\n{log_path}" if log_path is not None else ""
            MessageDialog.critical(
                None,
                "Wisc — Startup Error",
                f"Wisc encountered an unexpected error while starting:\n\n{type(error).__name__}: {error}{detail}",
            )
        if recorder is not None:
            recorder.save()
        sys.exit(1)
    smoke_ready = False
    if smoke_test:
        def check_window() -> None:
            nonlocal smoke_ready
            native_window = window.windowHandle()
            if (native_window is not None and native_window.isExposed()
                    and window._home_ready and window._intro is None and window.home.isVisible()):
                smoke_ready = True
                application.exit(0)

        smoke_timer = QTimer(window)
        smoke_timer.timeout.connect(check_window)
        smoke_timer.start(50)
        QTimer.singleShot(35_000, lambda: application.exit(1))
    exit_code = application.exec()
    window._shutdown()
    window.deleteLater()
    application.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    if recorder is not None:
        recorder.save()
    if smoke_test:
        if smoke_ready and exit_code == 0:
            print(f"Wisc window ready ({application.platformName()})", flush=True)
        else:
            print("Wisc did not show its Home window.", file=sys.stderr, flush=True)
            exit_code = 1
    sys.exit(exit_code)


if __name__ == "__main__":
    run()
