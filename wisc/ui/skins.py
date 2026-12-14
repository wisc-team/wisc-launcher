"""Qt Skins workspace for Wisc and Ely.by accounts."""

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QRectF, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from wisc.core.storage import load_settings
from wisc.services.skins import SkinRenderer
from wisc.ui import performance
from wisc.ui import theme as theme
from wisc.ui.components import (
    ElidedLabel, GlassButton, GlassPanel, PageHeader, enable_smooth_scroll, text_label,
)
from wisc.ui.icons import bind_button_icon
from wisc.ui.skin_viewer import SkinPreview
from wisc.ui.tasks import LatestServiceTask, ServiceRunner
from wisc.ui.theme import MUTED, ui_font
from wisc.ui.wardrobe import SkinSaveDialog, WardrobePanel


@dataclass
class _SkinState:
    account: dict[str, Any]
    choice: dict[str, str]
    renderer: SkinRenderer | None
    status: str
    warning: str = ""
    avatar: bytes = b""
    has_cape: bool = False
    wardrobe: list[dict] = field(default_factory=list)
    active_skin_id: str | None = None
    capes: list[dict] = field(default_factory=list)
    active_cape_id: str | None = None

    @property
    def offline(self) -> bool:
        return self.account.get("type") == "offline"

    @property
    def wisc(self) -> bool:
        return self.account.get("type") == "wisc"


def _require_account(expected: dict[str, Any]) -> dict[str, Any]:
    from wisc.core.storage import get_active_account

    account = get_active_account()
    keys = ("id", "type") if expected.get("type") == "wisc" else ("id", "type", "username")
    if any(account.get(key) != expected.get(key) for key in keys):
        raise ValueError("Your account changed. Refresh to reload it.")
    return account


@performance.timed("skins.load_state")
def _load_skin_state(expected: dict[str, Any] | None = None) -> _SkinState:
    # Import only when opening Skins: Home/Library do not initialize game storage.
    from PIL import Image
    from wisc.core.storage import get_active_account
    from wisc.services import skins

    account = _require_account(expected) if expected is not None else get_active_account()
    if account.get("type") == "offline":
        return _SkinState(account, {}, None, "Offline account")
    if account.get("type") == "wisc":
        model = "slim" if account.get("skin_model") == "slim" else "classic"
        images = {}
        warnings = []
        for kind in ("skin", "cape"):
            cached = skins.get_wisc_texture_path(account, kind)
            if cached is None:
                continue
            try:
                _, images[kind] = skins.read_wisc_texture(kind, cached)
            except (OSError, ValueError):
                warnings.append(f"The cached {kind} could not be opened.")
        skin = skins.ensure_64x64(images["skin"]) if "skin" in images else skins.get_default_skin(model)
        cape = images.get("cape")
        status = "Custom skin" if "skin" in images else ("Default Alex" if model == "slim" else "Default Steve")
        from wisc.services.wardrobe import cached_entries
        entries, active_id = cached_entries(account)
        capes, active_cape_id = cached_entries(account, kind="cape")
        return _SkinState(
            account, {"model": model}, skins.SkinRenderer(skin, model, "standing", cape=cape),
            status, " ".join(warnings), skins.render_head_avatar_bytes(skin, scale=6), has_cape=cape is not None,
            wardrobe=entries, active_skin_id=active_id,
            capes=capes, active_cape_id=active_cape_id,
        )
    choice = skins.load_active_skin_choice()
    model = choice.get("model", "classic")
    source = skins.get_skins_dir() / f"ely_{account.get('username', '').lower()}.png"
    try:
        metadata = json.loads(source.with_suffix(".json").read_text(encoding="utf-8"))
        model = "slim" if metadata.get("model") == "slim" else "classic"
    except (OSError, ValueError, AttributeError):
        pass

    skin = skins.get_default_skin(model)
    status = "Default Alex" if model == "slim" else "Default Steve"
    warning = ""
    if source.is_file():
        try:
            with Image.open(source) as image:
                if image.size not in ((64, 64), (64, 32)):
                    raise ValueError("Unsupported Minecraft skin dimensions.")
                skin = skins.ensure_64x64(image)
            status = "Ely.by skin"
        except (OSError, ValueError):
            warning = "The cached skin could not be opened. Refresh to try again."

    return _SkinState(
        account, choice, skins.SkinRenderer(skin, model, "standing"), status,
        warning, skins.render_head_avatar_bytes(skin, scale=6),
    )


def _sync_ely_skin(state: _SkinState, force: bool) -> _SkinState:
    from wisc.services import skins

    _require_account(state.account)
    data, model = skins.fetch_ely_skin(str(state.account.get("username", "")),
                                      force_refresh=force, timeout=6.0)
    _require_account(state.account)
    if skins.load_active_skin_choice() != state.choice:
        raise ValueError("Your skin changed. Refresh to reload it.")
    if data is None:
        raise OSError("Could not load your Ely.by skin. Try refreshing again.")
    if not skins.save_active_skin_choice("ely", model=model):
        raise OSError("Could not save your Ely.by skin. Try refreshing again.")
    return _load_skin_state(state.account)


class StatusDot(QWidget):
    """Small circular status indicator for the player appearance state."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(9, 9)
        self._color = QColor(MUTED)

    def set_color(self, color: str | QColor) -> None:
        new_color = QColor(color)
        if self._color != new_color:
            self._color = new_color
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(self._color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(1, 1, 7, 7)


def _glass_divider() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(theme.DIVIDER_STYLESHEET)
    return line


class _LockedBadgeIcon(QWidget):
    """Large centered lock icon matching the update-prompt card style."""

    def __init__(self, accent: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._accent = QColor(accent)
        self.setFixedSize(96, 96)

    def set_accent(self, accent: str) -> None:
        self._accent = QColor(accent)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        pen = QPen(QColor(theme.TEXT), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        shackle = QPainterPath()
        shackle.moveTo(cx - 12, cy - 4)
        shackle.lineTo(cx - 12, cy - 12)
        shackle.arcTo(QRectF(cx - 12, cy - 24, 24, 24), 180, -180)
        shackle.lineTo(cx + 12, cy - 4)
        painter.drawPath(shackle)

        body = QRectF(cx - 18, cy - 4, 36, 26)
        painter.drawRoundedRect(body, 6, 6)

        painter.setBrush(QColor(theme.TEXT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(cx - 3.2, cy + 5.5, 6.4, 6.4))


class SkinsPage(QWidget):
    cosmetics_changed = pyqtSignal(str)
    progress_changed = pyqtSignal(str, bool)
    accounts_requested = pyqtSignal()

    def __init__(self, runner: ServiceRunner, colors: dict[str, str], parent: QWidget | None = None,
                 *, settings: dict[str, object] | None = None):
        super().__init__(parent)
        self._runner = runner
        self._load_task = LatestServiceTask(runner, foreground=True)
        self._task = LatestServiceTask(runner)
        self._colors = colors
        self._state: _SkinState | None = None
        self._committed_state: _SkinState | None = None
        self._desired_equip: dict[str, str] = {}
        self._equip_in_flight = False
        self._equip_token: int | None = None
        self._locked_view: QWidget | None = None
        self._busy = False
        self._reload_pending = False
        self._synced_account: tuple | None = None
        self._skin_dialog: SkinSaveDialog | None = None
        self._cloud_offline = False
        self._notice = QTimer(self)
        self._notice.setSingleShot(True)
        self._notice.timeout.connect(lambda: self._set_message(""))

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(*theme.PAGE_MARGINS)
        page_layout.setSpacing(theme.PAGE_SPACING)
        page_layout.addWidget(PageHeader("Skins"))

        self.scroll = QScrollArea()
        self.scroll.setObjectName("skinsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._sync_scroll_gutter)
        self._sync_scroll_gutter()
        enable_smooth_scroll(self.scroll)

        scroll_content = QWidget()
        scroll_content.setObjectName("skinsContent")
        scroll_layout = QVBoxLayout(scroll_content)
        self._library_layout = scroll_layout
        scroll_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        scroll_layout.setContentsMargins(0, 8, 0, 16)
        scroll_layout.setSpacing(0)

        workspace = QWidget()
        self._workspace = workspace
        workspace.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        workspace_layout = QHBoxLayout(workspace)
        self._workspace_layout = workspace_layout
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.setSpacing(theme.PAGE_SPACING)

        preview_panel = QWidget()
        self._preview_panel = preview_panel
        preview_panel.setFixedHeight(480)
        preview_panel.setMinimumWidth(220)
        preview_panel.setMaximumWidth(380)
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(24, 20, 24, 20)
        preview_layout.setSpacing(12)
        self.preview = SkinPreview(runner)
        self.preview.setToolTip("Drag to rotate")
        self.preview.setAccessibleName("Player model")
        self.apply_settings(settings if settings is not None else load_settings())
        self.preview.setMinimumHeight(300)
        self.preview.render_failed.connect(self._error_message)
        preview_layout.addWidget(self.preview, 1)

        workspace_layout.addWidget(preview_panel, 2, Qt.AlignmentFlag.AlignVCenter)

        details_panel = GlassPanel(radius=theme.RADIUS_CARD)
        self._details_panel = details_panel
        details_panel.setMinimumWidth(300)
        details_layout = QVBoxLayout(details_panel)
        details_layout.setContentsMargins(24, 20, 24, 20)
        details_layout.setSpacing(12)

        header_layout = QGridLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        self._wardrobe_title = text_label("Wardrobe", theme.FONT_SECTION_HEADING, bold=True)
        self._wardrobe_title.setFont(theme.ui_font(theme.FONT_SECTION_HEADING, family=theme.DISPLAY_FONT_FAMILY, bold=True))
        self._wardrobe_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self._wardrobe_title, 0, 0)
        account_header = QHBoxLayout()
        account_header.addStretch(1)
        self.account_badge = text_label("", theme.FONT_SMALL, bold=True)
        self.account_badge.setObjectName("accountBadge")
        account_header.addWidget(self.account_badge)
        self.refresh = GlassButton("Refresh skin")
        self.refresh.setFixedHeight(36)
        self.refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        bind_button_icon(self.refresh, "refresh", size=theme.ICON_BTN)
        self.refresh.clicked.connect(self._refresh)
        account_header.addWidget(self.refresh)
        header_layout.addLayout(account_header, 0, 0)
        details_layout.addLayout(header_layout)

        self._identity = QWidget()
        identity = QHBoxLayout(self._identity)
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(14)
        self.avatar = QLabel()
        self.avatar.setFixedSize(56, 56)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setObjectName("skinAvatar")
        identity.addWidget(self.avatar)
        player_details = QVBoxLayout()
        player_details.setSpacing(4)
        self.player = ElidedLabel("")
        self.player.setFont(ui_font(theme.FONT_PLAYER, bold=True))
        player_details.addWidget(self.player)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_dot = StatusDot()
        status_row.addWidget(self.status_dot)
        self.status = text_label("", theme.FONT_DETAIL, muted=True)
        status_row.addWidget(self.status)
        status_row.addStretch(1)
        player_details.addLayout(status_row)
        identity.addLayout(player_details, 1)
        details_layout.addWidget(self._identity)
        self._identity_divider = _glass_divider()
        details_layout.addWidget(self._identity_divider)
        self._skin_heading = text_label("Your skin", theme.FONT_SECTION_HEADING, bold=True)
        scroll_layout.addWidget(self._skin_heading)
        self.skin_hint = text_label("Change your skin on Ely.by, then refresh here.", theme.FONT_BODY, muted=True)
        self.skin_hint.setWordWrap(True)
        scroll_layout.addWidget(self.skin_hint)

        self._wisc_controls = QWidget()
        wisc_controls = QVBoxLayout(self._wisc_controls)
        wisc_controls.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        wisc_controls.setContentsMargins(0, 0, 0, 0)
        wisc_controls.setSpacing(theme.TOOLBAR_GAP)
        self.wardrobe = WardrobePanel()
        self.wardrobe.equip_requested.connect(self._equip_wisc_skin)
        self.wardrobe.add_requested.connect(lambda: self._pick_wisc_texture("skin"))
        self.wardrobe.manage_requested.connect(self._manage_wisc_skin)
        wisc_controls.addWidget(self.wardrobe)
        wisc_controls.addSpacing(20)
        self.capes = WardrobePanel(kind="cape")
        self.capes.equip_requested.connect(self._equip_wisc_cape)
        self.capes.add_requested.connect(lambda: self._pick_wisc_texture("cape"))
        self.capes.manage_requested.connect(lambda key, action: self._manage_wisc_skin(key, action, kind="cape"))
        wisc_controls.addWidget(self.capes)
        scroll_layout.addWidget(self._wisc_controls)
        self._wisc_controls.hide()

        self.manage = GlassButton("Manage on Ely.by", accented=True)
        self.manage.setFixedHeight(theme.PRIMARY_BUTTON_HEIGHT)
        self.manage.setCursor(Qt.CursorShape.PointingHandCursor)
        bind_button_icon(self.manage, "external-link", size=theme.ICON_BTN)
        self.manage.clicked.connect(self._open_manager)
        scroll_layout.addWidget(self.manage)
        scroll_layout.addStretch(1)
        self.scroll.setWidget(scroll_content)
        details_layout.addWidget(self.scroll, 1)

        self.message = text_label("", theme.FONT_DETAIL, muted=True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.hide()
        details_layout.addWidget(self.message)
        workspace_layout.addWidget(details_panel, 3)

        self._body_stack = QStackedWidget()
        self._body_stack.addWidget(workspace)
        page_layout.addWidget(self._body_stack, 1)
        self._set_busy(False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "_workspace_layout"):
            return
        height = max(280, min(560, self.height() - 135))
        self.preview.setMinimumHeight(180)
        self._preview_panel.setFixedHeight(height)

    def _sync_scroll_gutter(self, *_args) -> None:
        # Reserve the same total width with and without a visible scrollbar.
        # The cards never move under the thumb or jump when overflow changes.
        bar = self.scroll.verticalScrollBar()
        bar_width = bar.sizeHint().width() if bar.maximum() > bar.minimum() else 0
        gutter = max(16, 24 - bar_width)
        if self.scroll.viewportMargins().right() != gutter:
            self.scroll.setViewportMargins(0, 0, gutter, 0)

    def _layout_for_account(self, *, wisc: bool) -> None:
        # Ely.by has a short handoff form; only a cloud wardrobe needs a tall panel.
        self._details_panel.setMaximumWidth(16777215 if wisc else 560)
        self._details_panel.setMinimumHeight(0 if wisc else 360)
        self._details_panel.setMaximumHeight(16777215 if wisc else 360)
        self._workspace_layout.setAlignment(
            self._details_panel,
            Qt.AlignmentFlag(0) if wisc else Qt.AlignmentFlag.AlignVCenter,
        )
        self._workspace_layout.setAlignment(
            Qt.AlignmentFlag(0) if wisc else Qt.AlignmentFlag.AlignHCenter,
        )
        self._library_layout.setSpacing(0 if wisc else 12)

    def _ensure_locked_view(self) -> QWidget:
        if self._locked_view is not None:
            return self._locked_view
        locked_view = QWidget()
        locked_root = QVBoxLayout(locked_view)
        locked_root.setContentsMargins(0, 0, 0, 0)
        locked_root.setSpacing(0)
        locked_root.addStretch(1)

        locked_row = QHBoxLayout()
        locked_row.addStretch(1)

        locked_card = GlassPanel(radius=theme.RADIUS_PANEL)
        locked_card.setMaximumWidth(560)
        locked_card.setMinimumWidth(460)
        locked_layout = QVBoxLayout(locked_card)
        locked_layout.setContentsMargins(36, 36, 36, 34)
        locked_layout.setSpacing(14)

        self._locked_badge = _LockedBadgeIcon(self._colors["btn_primary"], locked_card)
        locked_layout.addWidget(self._locked_badge, 0, Qt.AlignmentFlag.AlignHCenter)
        locked_layout.addSpacing(4)

        heading = text_label("Skins are locked", theme.FONT_DIALOG_TITLE, bold=True)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        locked_layout.addWidget(heading)

        description = text_label(
            "Character customization is unavailable for offline accounts. "
            "Sign in with a Wisc or Ely.by account to manage your skin.",
            theme.FONT_BODY,
            muted=True,
        )
        description.setWordWrap(True)
        description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        locked_layout.addWidget(description)

        locked_layout.addSpacing(10)

        locked_buttons = QHBoxLayout()
        locked_buttons.addStretch(1)
        self._accounts_btn = GlassButton("Go to Accounts", accented=True)
        self._accounts_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        self._accounts_btn.setMinimumWidth(180)
        self._accounts_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bind_button_icon(self._accounts_btn, "user-plus", size=theme.ICON_BTN)
        self._accounts_btn.clicked.connect(self.accounts_requested.emit)
        locked_buttons.addWidget(self._accounts_btn)
        locked_buttons.addStretch(1)
        locked_layout.addLayout(locked_buttons)

        locked_row.addWidget(locked_card)
        locked_row.addStretch(1)
        locked_root.addLayout(locked_row)
        locked_root.addStretch(1)

        self._locked_view = locked_view
        self._body_stack.addWidget(locked_view)
        return locked_view

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._colors = colors
        if self._locked_view is not None:
            self._locked_badge.set_accent(colors["btn_primary"])
            self._accounts_btn.update()
        for button in (self.manage, self.refresh):
            button.update()
        if self._state is not None:
            self._update_status_indicator(self._state)
            self.wardrobe.set_entries(self._state.wardrobe, self._state.active_skin_id, colors)
            self.capes.set_entries(self._state.capes, self._state.active_cape_id, colors)

    def apply_settings(self, settings: dict) -> None:
        self.preview.set_animation_options(
            idle_animations=bool(settings.get("skin_idle_animations", True)),
            cursor_tracking=bool(settings.get("skin_cursor_tracking", True)),
            reduce_motion=bool(settings.get("reduce_motion", False)),
        )

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh.setEnabled(not busy)
        self.manage.setEnabled(not busy and self._state is not None and self._state.account.get("type") == "ely")
        wisc_ready = not busy and not self._cloud_offline and self._state is not None and self._state.wisc
        self.capes.set_busy(not wisc_ready)
        self.wardrobe.set_busy(not wisc_ready)
        if not busy:
            self.progress_changed.emit("", False)

    def _set_message(self, message: str, *, error: bool = False, transient: bool = False) -> None:
        self._notice.stop()
        self.message.setProperty("muted", not error)
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setText(message)
        self.message.setVisible(bool(message))
        if message and transient:
            self._notice.start(3500)

    def _error_message(self, message: str) -> None:
        self._set_message(message, error=True)

    def _run(self, operation: Callable, message: str, *, changed: bool = False, success: str = "",
             sync_after: bool = False, force: bool = False, foreground: bool = False) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self._set_message("")
        self.progress_changed.emit(message, True)

        def reload_pending() -> bool:
            if not self._reload_pending:
                return False
            self._reload_pending = False
            self._set_busy(False)
            self._reload()
            return True

        def ready(state: _SkinState) -> None:
            if reload_pending():
                return
            try:
                _require_account(state.account)
            except ValueError:
                self._set_busy(False)
                self._reload()
                return
            if not foreground:
                self._cloud_offline = False
            self._display(state)
            self._set_busy(False)
            self._set_message(state.warning, error=bool(state.warning))
            if changed:
                self._synced_account = tuple(state.account.get(k) for k in ("id", "type", "username"))
                self.cosmetics_changed.emit(str(state.account["id"]))
            if sync_after and not state.offline:
                key = tuple(state.account.get(k) for k in ("id", "type", "username"))
                if force or self._synced_account != key or (not state.wisc and state.choice.get("skin_type") != "ely"):
                    self._sync(force)

        def failed(error: Exception) -> None:
            if reload_pending():
                return
            from wisc.services.wisc_auth import WiscNetworkError
            if isinstance(error, WiscNetworkError) and self._state is not None and self._state.wisc:
                self._cloud_offline = True
            self._set_busy(False)
            if self._state is not None:
                self._display(self._state)
            self._error_message(str(error))

        task = self._load_task if foreground else self._task
        task.submit(operation, ready, failed)

    def _update_status_indicator(self, state: _SkinState) -> None:
        self.account_badge.setText("Wisc" if state.wisc else ("Offline" if state.offline else "Ely.by"))
        self.status.setText(state.status)
        active = state.status in ("Ely.by skin", "Local skin", "Custom skin") and not state.warning
        self.status_dot.set_color(self._colors["btn_primary"] if active else MUTED)

    def _display(self, state: _SkinState) -> None:
        if self._state is None or self._state.account.get("id") != state.account.get("id"):
            self._cloud_offline = False
        previous_renderer = self._state.renderer if self._state is not None else None
        self._state = state
        if state.offline:
            self.preview.set_renderer(None)
            self._body_stack.setCurrentWidget(self._ensure_locked_view())
            return
        if (previous_renderer is not None and state.renderer is not None
                and state.renderer.preview_key == previous_renderer.preview_key):
            state.renderer = previous_renderer

        self._body_stack.setCurrentWidget(self._workspace)
        self._layout_for_account(wisc=state.wisc)
        self._identity.setVisible(not state.wisc)
        self._identity_divider.setVisible(not state.wisc)
        self._wardrobe_title.setVisible(state.wisc)
        self.account_badge.setVisible(not state.wisc)
        self.player.setText(str(state.account.get("username", "Player")))
        self._update_status_indicator(state)
        avatar = QPixmap()
        if avatar.loadFromData(state.avatar):
            self.avatar.setPixmap(avatar.scaled(
                48, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation,
            ))
        else:
            self.avatar.clear()
        self._wisc_controls.setVisible(state.wisc)
        self._skin_heading.setVisible(not state.wisc)
        self.skin_hint.setVisible(not state.wisc)
        self.manage.setVisible(not state.wisc)
        self.refresh.setText("" if state.wisc else "Refresh skin")
        self.refresh.setAccessibleName("Refresh wardrobe" if state.wisc else "Refresh skin")
        self.refresh.setToolTip("Refresh wardrobe" if state.wisc else "Refresh skin")
        self.refresh.setMaximumWidth(36 if state.wisc else 16777215)
        if state.wisc:
            self.wardrobe.set_entries(state.wardrobe, state.active_skin_id, self._colors)
            self.capes.set_entries(state.capes, state.active_cape_id, self._colors)
        else:
            self.skin_hint.setText("Change your skin on Ely.by, then refresh here.")
            self.manage.setToolTip("Open the Ely.by skin manager")
        self.preview.set_renderer(state.renderer)

    def _sync(self, force: bool) -> None:
        state = self._state
        if state is None or state.offline:
            return
        if state.wisc:
            def refresh() -> _SkinState:
                from wisc.services.wardrobe import refresh_wardrobe

                account = _require_account(state.account)
                refresh_wardrobe(account["id"], force=force)
                return _load_skin_state(state.account)

            self._run(refresh, "Refreshing textures…", changed=True,
                      success="Textures refreshed." if force else "")
        else:
            self._run(lambda: _sync_ely_skin(state, force), "Refreshing skin\u2026",
                      changed=True, success="Skin refreshed." if force else "")

    def _equip_wisc_skin(self, texture_id: str) -> None:
        self._equip_wisc_cosmetic("skin", texture_id)

    def _equip_wisc_cape(self, texture_id: str) -> None:
        self._equip_wisc_cosmetic("cape", texture_id)

    def _build_optimistic_state(self, state: _SkinState, kind: str, row: dict) -> _SkinState | None:
        from wisc.services import skins, wardrobe

        account = state.account
        skin_id = row["id"] if kind == "skin" else state.active_skin_id
        cape_id = row["id"] if kind == "cape" else state.active_cape_id
        skin_row = row if kind == "skin" else next((r for r in state.wardrobe if r["id"] == skin_id), None)
        cape_row = row if kind == "cape" else next((r for r in state.capes if r["id"] == cape_id), None)

        model = "slim" if (skin_row or {}).get("model") == "slim" or (skin_row is None and state.choice.get("model") == "slim") else "classic"
        try:
            if skin_row is not None:
                _, raw_skin = skins.read_wisc_texture("skin", wardrobe._image_path(account, skin_row))
                skin_img = skins.ensure_64x64(raw_skin)
                status = "Custom skin"
            else:
                cached_skin = skins.get_wisc_texture_path(account, "skin")
                if cached_skin is not None:
                    _, raw_skin = skins.read_wisc_texture("skin", cached_skin)
                    skin_img = skins.ensure_64x64(raw_skin)
                    status = "Custom skin"
                else:
                    skin_img = skins.get_default_skin(model)
                    status = "Default Alex" if model == "slim" else "Default Steve"
            cape_img = None
            if cape_row is not None:
                _, cape_img = skins.read_wisc_texture("cape", wardrobe._image_path(account, cape_row))
            elif state.has_cape:
                cached_cape = skins.get_wisc_texture_path(account, "cape")
                if cached_cape is not None:
                    _, cape_img = skins.read_wisc_texture("cape", cached_cape)
        except (OSError, ValueError):
            return None

        renderer = skins.SkinRenderer(skin_img, model, "standing", cape=cape_img)
        avatar = skins.render_head_avatar_bytes(skin_img, scale=6) if kind == "skin" else state.avatar
        return _SkinState(
            account={**account, "skin_model": model},
            choice={"model": model},
            renderer=renderer,
            status=status,
            warning="",
            avatar=avatar,
            has_cape=cape_img is not None,
            wardrobe=state.wardrobe,
            active_skin_id=skin_id,
            capes=state.capes,
            active_cape_id=cape_id,
        )

    def _equip_wisc_cosmetic(self, kind: str, texture_id: str) -> None:
        state = self._state
        if self._busy or state is None or not state.wisc:
            return
        current_id = state.active_skin_id if kind == "skin" else state.active_cape_id
        if texture_id == current_id:
            if kind == "skin":
                self.wardrobe.set_entries(state.wardrobe, state.active_skin_id, self._colors)
            return
        entries = state.wardrobe if kind == "skin" else state.capes
        row = next((r for r in entries if r["id"] == texture_id), None)
        if row is None:
            return

        optimistic = self._build_optimistic_state(state, kind, row)
        if optimistic is None:
            def save() -> _SkinState:
                from wisc.services.wardrobe import activate_skin

                account = _require_account(state.account)
                activate_skin(account["id"], texture_id)
                return _load_skin_state(account)

            self._run(save, f"Applying {kind}…", changed=True, success=f"{kind.capitalize()} equipped.")
            return

        if self._committed_state is None and not self._equip_in_flight:
            self._committed_state = state
        self._set_message("")
        self._display(optimistic)
        self._desired_equip[kind] = texture_id
        if not self._equip_in_flight:
            self._pump_equip()

    def _pump_equip(self) -> None:
        if self._equip_in_flight or not self._desired_equip or self._state is None or not self._state.wisc:
            return
        kind = next(iter(self._desired_equip))
        texture_id = self._desired_equip.pop(kind)
        account = dict(self._state.account)
        self._equip_in_flight = True
        self.progress_changed.emit(f"Applying {kind}…", True)

        def save() -> _SkinState:
            from wisc.services.wardrobe import activate_skin

            acc = _require_account(account)
            activate_skin(acc["id"], texture_id)
            return _load_skin_state(acc)

        def ready(server_state: _SkinState) -> None:
            self._equip_token = None
            self._equip_in_flight = False
            try:
                _require_account(account)
            except ValueError:
                self._desired_equip.clear()
                self._committed_state = None
                self._reload()
                return
            self._cloud_offline = False
            self._committed_state = server_state
            if self._desired_equip:
                self._pump_equip()
                return
            self._committed_state = None
            self.progress_changed.emit("", False)
            self._display(server_state)
            self._set_message(server_state.warning, error=bool(server_state.warning))
            self._synced_account = tuple(server_state.account.get(k) for k in ("id", "type", "username"))
            self.cosmetics_changed.emit(str(server_state.account["id"]))
            if self._reload_pending:
                self._reload_pending = False
                self._reload()

        def failed(error: Exception) -> None:
            self._equip_token = None
            self._equip_in_flight = False
            try:
                _require_account(account)
            except ValueError:
                self._desired_equip.clear()
                self._committed_state = None
                self._reload()
                return
            from wisc.services.wisc_auth import WiscNetworkError
            if isinstance(error, WiscNetworkError) and self._state is not None and self._state.wisc:
                self._cloud_offline = True
                self._set_busy(False)
            committed = self._committed_state
            self._committed_state = None
            self._desired_equip.clear()
            self.progress_changed.emit("", False)
            if committed is not None:
                self._display(committed)
            self._error_message(str(error))

        self._equip_token = self._runner.submit(save, ready, failed)

    def _manage_wisc_skin(self, texture_id: str, action: str, *, kind: str = "skin") -> None:
        if self._busy or self._state is None or not self._state.wisc:
            return
        entries = self._state.wardrobe if kind == "skin" else self._state.capes
        row = next((dict(row) for row in entries if row["id"] == texture_id), None)
        if row is None:
            return
        row["active"] = texture_id == (self._state.active_skin_id if kind == "skin" else self._state.active_cape_id)
        if action == "replace":
            self._pick_wisc_texture(kind, row=row)
        else:
            self._open_skin_dialog(row=row, deleting=action == "delete", kind=kind)

    def _open_skin_dialog(self, *, path: Path | None = None, row: dict | None = None,
                          deleting: bool = False, kind: str = "skin") -> None:
        if self._skin_dialog is not None:
            self._skin_dialog.raise_()
            return
        account = self._state.account
        dialog = SkinSaveDialog(self._runner, account, self, path=path, row=row, deleting=deleting, kind=kind)
        self._skin_dialog = dialog

        def done(result: int) -> None:
            self._skin_dialog = None
            dialog.deleteLater()
            self._reload()
            if result:
                self.cosmetics_changed.emit(str(account["id"]))

        dialog.finished.connect(done)
        dialog.open()

    def _pick_wisc_texture(self, kind: str, *, row: dict | None = None) -> None:
        state = self._state
        if self._busy or state is None or not state.wisc:
            return
        path, _ = QFileDialog.getOpenFileName(self, f"Choose a {kind} PNG", "", "PNG images (*.png)")
        if not path:
            return
        entries = state.wardrobe if kind == "skin" else state.capes
        if row is None and len(entries) >= 10:
            self._error_message(f"All 10 {kind} slots are full. Replace or delete one.")
            return
        self._open_skin_dialog(path=Path(path), row=row, kind=kind)

    def _reload(self, *, force: bool = False) -> None:
        if self._busy or self._equip_in_flight:
            self._reload_pending = True
            return
        self._run(_load_skin_state, "Loading skin\u2026", sync_after=True, force=force, foreground=True)

    def account_changed(self, account: dict[str, Any]) -> None:
        """Reload on account switches, coalescing with any in-flight operation."""
        keys = ("id", "type", "username")
        if self._state is not None and all(
            self._state.account.get(key) == account.get(key) for key in keys
        ):
            return
        self._desired_equip.clear()
        self._committed_state = None
        if self._equip_token is not None:
            self._runner.cancel(self._equip_token)
            self._equip_token = None
        if self._equip_in_flight:
            self._equip_in_flight = False
            self.progress_changed.emit("", False)
        self._synced_account = None
        self._reload()

    def _refresh(self) -> None:
        self._synced_account = None
        self._reload(force=True)

    def _open_manager(self) -> None:
        if self._state is None or self._state.account.get("type") != "ely" or self._busy:
            return
        if not QDesktopServices.openUrl(QUrl("https://ely.by/skins")):
            self._error_message("Could not open Ely.by. Visit ely.by/skins in your browser.")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reload()

    def shutdown(self) -> None:
        self._desired_equip.clear()
        self._committed_state = None
        if self._equip_token is not None:
            self._runner.cancel(self._equip_token)
            self._equip_token = None
        self._equip_in_flight = False
        self._load_task.close()
        self._task.close()
        self._set_busy(False)
        self.preview.shutdown()
        self._state = None
