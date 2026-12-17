"""Scrollable profile library composed from the shared Qt artwork cards."""

from typing import Sequence

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from wisc.ui import theme as theme
from wisc.ui.components import (
    GlassButton, GlassLineEdit, GlassPanel, LauncherComboBox, PageHeader, played_ago, text_label,
)
from wisc.ui.icons import bind_button_icon, empty_state_icon
from wisc.ui.images import ContentImages
from wisc.ui.content import ContentItem, ProfileGrid
from wisc.ui.home import HomeProfile
from wisc.ui.tasks import ServiceRunner


class LibraryPage(QWidget):
    profile_selected = pyqtSignal(str)
    action_requested = pyqtSignal(str, str)
    create_requested = pyqtSignal()

    def __init__(self, profiles: Sequence[HomeProfile], colors: dict[str, str],
                 parent: QWidget | None = None, *, runner: ServiceRunner):
        super().__init__(parent)
        self._images = ContentImages(runner, self)
        self._profiles = list(profiles)
        self._layout_signature = None
        self._selected_id: str | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*theme.PAGE_MARGINS)
        layout.setSpacing(theme.PAGE_SPACING)
        heading = PageHeader("Library")
        self.count = text_label("", theme.FONT_BODY, muted=True)
        heading.add_action(self.count)
        create = GlassButton("New instance", accented=True)
        create.setFixedHeight(theme.PRIMARY_BUTTON_HEIGHT)
        bind_button_icon(create, "plus", size=theme.ICON_BTN, colors=colors)
        create.clicked.connect(self.create_requested.emit)
        heading.add_action(create)
        self.create_button = create
        layout.addWidget(heading)

        filters = QHBoxLayout()
        filters.setSpacing(theme.TOOLBAR_GAP)
        self.search = GlassLineEdit(search_icon=True)
        self.search.setPlaceholderText("Search by name, version or loader")
        self.search.setToolTip("Search profiles  (Ctrl+F)")
        self.search.setAccessibleName("Search profiles")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(theme.FIELD_HEIGHT)
        self.search.textChanged.connect(self._filter_changed)
        filters.addWidget(self.search, 1)
        self.loader_filter = LauncherComboBox(height=theme.FIELD_HEIGHT, min_width=136, max_width=220)
        self.loader_filter.addItem("All loaders")
        self.loader_filter.addItems(sorted({profile.loader for profile in profiles}))
        self.loader_filter.setAccessibleName("Filter by loader")
        self.loader_filter.currentTextChanged.connect(self._filter_changed)
        filters.addWidget(self.loader_filter)
        self.sort = LauncherComboBox(height=theme.FIELD_HEIGHT, min_width=160, max_width=220, prefix="Sort:")
        self.sort.addItems(("Saved order", "Name A\u2013Z", "Name Z\u2013A"))
        self.sort.setAccessibleName("Sort profiles")
        self.sort.currentTextChanged.connect(self._filter_changed)
        filters.addWidget(self.sort)
        self.results = QStackedWidget()
        self.scroll = ProfileGrid(self._images)
        self.scroll.setAccessibleName("Profile library")
        self.scroll.set_accent(colors["btn_primary"], colors["btn_primary_text"])
        self.scroll.item_opened.connect(lambda item: self.profile_selected.emit(item.key))
        self.scroll.action_requested.connect(self._action_requested)
        self.results.addWidget(self.scroll)
        self.empty_host = QWidget()
        empty_layout = QVBoxLayout(self.empty_host)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.addStretch(1)
        empty_card = GlassPanel(radius=theme.RADIUS_CARD)
        empty_card.setMaximumWidth(420)
        card_layout = QVBoxLayout(empty_card)
        card_layout.setContentsMargins(28, 24, 28, 24)
        card_layout.setSpacing(10)
        card_layout.addWidget(empty_state_icon("package"))
        self.empty_title = text_label("No profiles yet", theme.FONT_DIALOG_TITLE, bold=True)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self.empty_title)
        self.empty_note = text_label("Create a profile to start playing.", theme.FONT_BODY, muted=True)
        self.empty_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_note.setWordWrap(True)
        card_layout.addWidget(self.empty_note)
        self.empty_create = GlassButton("New instance", accented=True)
        self.empty_create.setFixedHeight(theme.BUTTON_HEIGHT)
        bind_button_icon(self.empty_create, "plus", size=theme.ICON_BTN, colors=colors)
        self.empty_create.clicked.connect(self.create_requested.emit)
        card_layout.addWidget(self.empty_create, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addWidget(empty_card, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addStretch(1)
        self.results.addWidget(self.empty_host)
        body = QVBoxLayout()
        body.setSpacing(theme.PAGE_SPACING)
        body.addLayout(filters)
        body.addWidget(self.results, 1)
        layout.addLayout(body, 1)
        self._reflow()

    def _action_requested(self, item: ContentItem, action: str) -> None:
        if action != "menu":
            self.action_requested.emit(item.key, action)

    def showEvent(self, event) -> None:
        self._images.set_visible(True)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._images.set_visible(False)
        super().hideEvent(event)

    def focus_search(self) -> None:
        """Focus the profile search field (Ctrl+F)."""
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def set_selected(self, profile_id: str) -> None:
        self._selected_id = profile_id
        self.scroll.selected_id = profile_id
        self.scroll.viewport().update()

    def set_profile_actions_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.create_button.setEnabled(enabled)
        self.empty_create.setEnabled(enabled)

    def set_profiles(self, profiles: Sequence[HomeProfile], selected_id: str | None = None) -> None:
        self._profiles = list(profiles)
        current_loader = self.loader_filter.currentText()
        self.loader_filter.blockSignals(True)
        self.loader_filter.clear()
        self.loader_filter.addItem("All loaders")
        self.loader_filter.addItems(sorted({profile.loader for profile in profiles}))
        if self.loader_filter.findText(current_loader) >= 0:
            self.loader_filter.setCurrentText(current_loader)
        self.loader_filter.blockSignals(False)
        if selected_id is not None:
            self._selected_id = selected_id
            self.scroll.selected_id = selected_id
        self._layout_signature = None
        self._reflow()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self.scroll.set_accent(colors["btn_primary"], colors["btn_primary_text"])

    def _filter_changed(self, value: str) -> None:
        self.scroll.verticalScrollBar().setValue(0)
        self._layout_signature = None
        self._reflow()

    def _visible_profiles(self) -> list[HomeProfile]:
        query = self.search.text().strip().casefold()
        loader = self.loader_filter.currentText()
        profiles = [profile for profile in self._profiles
                    if (loader == "All loaders" or profile.loader == loader)
                    and (not query or query in (
                        f"{profile.name} {profile.version} {profile.loader}"
                        f"{' wisc client' if profile.wisc_client else ''}"
                        f"{' fps boost' if profile.fps_boost else ''}"
                    ).casefold())]
        if self.sort.currentIndex():
            profiles.sort(key=lambda profile: profile.name.casefold(), reverse=self.sort.currentIndex() == 2)
        return profiles

    def _reflow(self) -> None:
        profiles = self._visible_profiles()
        signature = tuple((profile.id, profile.last_played) for profile in profiles)
        if signature == self._layout_signature:
            return
        self._layout_signature = signature
        total = len(self._profiles)
        count = str(total) if len(profiles) == total else f"{len(profiles)} of {total}"
        self.count.setText(f"{count} profile{'s' if total != 1 else ''}")
        if profiles:
            self.scroll.set_items([ContentItem(profile.id, profile.name,
                                              details=self._details(profile), payload=profile)
                                   for profile in profiles])
            self.results.setCurrentWidget(self.scroll)
        else:
            filtered = bool(self._profiles)
            self.empty_title.setText("No matches" if filtered else "No profiles yet")
            self.empty_note.setText(
                "Try a different search or loader filter." if filtered
                else "Create a profile to start playing. Existing Minecraft installations are imported automatically."
            )
            self.empty_create.setVisible(not filtered)
            self.results.setCurrentWidget(self.empty_host)

    @staticmethod
    def _details(profile: HomeProfile) -> str:
        parts = [profile.version, profile.loader]
        if profile.wisc_client:
            parts.append("Wisc Client")
        if profile.fps_boost:
            parts.append("FPS Boost")
        played = played_ago(profile.last_played)
        if played:
            parts.append(played)
        return " \u00b7 ".join(parts)
