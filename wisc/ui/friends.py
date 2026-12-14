"""Friends, requests and direct messages for the active Wisc account."""

from __future__ import annotations

from datetime import datetime, timedelta
from html import escape
from typing import Callable
from uuid import uuid4

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QPainter, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
    QApplication, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from wisc.services.wisc_auth import is_valid_username
from wisc.ui import theme
from wisc.ui.account_widgets import AccountAccessView
from wisc.ui.components import (
    ElidedLabel, GlassButton, GlassLineEdit, GlassMenu, GlassPanel, HorizontalDivider,
    LauncherComboBox, PageHeader, _rounded_rect_path, SlidingTabBar, attach_bottom_fade,
    attach_top_fade, enable_smooth_scroll, text_label,
)
from wisc.ui.dialogs import MessageDialog
from wisc.ui.friend_heads import FriendHeads
from wisc.ui.friend_sync import FriendSync
from wisc.ui.icons import bind_button_icon, empty_state_icon, refresh_themed_icons


_RELATIONS = {"incoming": "Wants to be friends", "outgoing": "Request sent", "blocked": "Blocked"}


def _action(label: str, callback: Callable, *, primary: bool = False, icon: str = "") -> GlassButton:
    button = GlassButton(label, accented=primary)
    button.setFixedHeight(theme.BUTTON_HEIGHT)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback)
    if icon:
        bind_button_icon(button, icon)
    return button


def _field(hint: str) -> GlassLineEdit:
    field = GlassLineEdit()
    field.setFixedHeight(theme.BUTTON_HEIGHT)
    field.setPlaceholderText(hint)
    field.setAccessibleName(hint)
    return field


def _icon_action(icon: str, hint: str, callback: Callable) -> GlassButton:
    button = GlassButton("", opacity=0.0, border=False)
    button.setFixedSize(theme.COMPACT_HEIGHT, theme.COMPACT_HEIGHT)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(callback)
    bind_button_icon(button, icon)
    button.setAccessibleName(hint)
    button.setToolTip(hint)
    return button


class _ChatHistory(QTextBrowser):
    """QTextBrowser that paints rounded glass/accent chat bubbles behind message blocks."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._bubbles: dict[int, bool] = {}
        self._accent = QColor(theme.DEFAULT_ACCENT)
        self._latest_button: QPushButton | None = None

    def set_latest_button(self, button: QPushButton) -> None:
        self._latest_button = button
        self.position_latest()

    def position_latest(self) -> None:
        button = self._latest_button
        if button is None:
            return
        button.adjustSize()
        vp = self.viewport().geometry()
        x = vp.x() + max(0, (vp.width() - button.width()) // 2)
        y = vp.y() + max(0, vp.height() - button.height() - 12)
        button.move(x, y)
        button.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.position_latest()

    def set_bubbles(self, bubbles: dict[int, bool], accent: str) -> None:
        self._bubbles = bubbles
        self._accent = QColor(accent)
        self.viewport().update()

    def clear(self) -> None:
        self._bubbles.clear()
        super().clear()

    def paintEvent(self, event) -> None:
        if self._bubbles:
            doc = self.document()
            layout = doc.documentLayout()
            scroll_x = self.horizontalScrollBar().value()
            scroll_y = self.verticalScrollBar().value()
            view_h = self.viewport().height()
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.translate(-scroll_x, -scroll_y)
            painter.setPen(Qt.PenStyle.NoPen)
            first = self.cursorForPosition(QPoint(0, 0)).blockNumber()
            last = self.cursorForPosition(QPoint(0, view_h)).blockNumber()
            for block_num in range(max(0, first - 1), last + 2):
                if block_num not in self._bubbles:
                    continue
                mine = self._bubbles[block_num]
                block = doc.findBlockByNumber(block_num)
                if not block.isValid() or block.layout() is None or block.layout().lineCount() == 0:
                    continue
                br = layout.blockBoundingRect(block)
                if br.bottom() + 8 < scroll_y or br.top() - 8 > scroll_y + view_h:
                    continue
                text_rect = QRectF()
                for i in range(block.layout().lineCount()):
                    line_rect = block.layout().lineAt(i).naturalTextRect().translated(br.topLeft())
                    text_rect = line_rect if text_rect.isNull() else text_rect.united(line_rect)
                if text_rect.isNull():
                    continue
                bubble = text_rect.adjusted(-14, -8, 14, 8)
                # A shared edge visually joins adjacent messages in the same run.
                top = 5 if block_num - 1 in self._bubbles else 16
                bottom = 5 if block_num + 1 in self._bubbles else 16
                corners = (16, top, bottom, 16) if mine else (top, 16, 16, bottom)
                painter.setBrush(self._accent if mine else theme.with_alpha(theme.TEXT, 31))
                painter.drawPath(_rounded_rect_path(bubble, theme.scaled_radius(corners)))
            painter.end()
        super().paintEvent(event)


class FriendsPage(QWidget):
    accounts_requested = pyqtSignal()

    def __init__(self, sync: FriendSync, colors: dict[str, str]):
        super().__init__()
        self.sync = sync
        self.heads = FriendHeads(sync.runner, self)
        self.heads.changed.connect(self._update_head)
        self._head_timer = QTimer(self, singleShot=True, interval=60)
        self._head_timer.timeout.connect(self._load_heads)
        self._faces: dict[str, QLabel] = {}
        self.peer = ""
        self._loaded = False
        self.drafts: dict[str, str] = {}
        self._typing = QTimer(self, singleShot=True, interval=5500)
        self._typing.timeout.connect(self._details)
        self._typing_delay = QTimer(self, singleShot=True, interval=400)
        self._typing_delay.timeout.connect(self.sync.typing)
        self.sync.live.typing.connect(self._show_typing)
        self.sync.delivery.connect(self._delivery)
        self.messages: list[dict] = []
        self.rows: dict[str, GlassButton] = {}
        self._last_list = None
        self._busy = False
        self._notice = QTimer(self, singleShot=True, interval=6000)
        self._notice.timeout.connect(lambda: self.feedback.setText(self.sync.error))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*theme.PAGE_MARGINS)
        outer.setSpacing(theme.PAGE_SPACING)
        header = PageHeader("Friends")
        self.feedback = ElidedLabel()
        self.feedback.setFont(theme.ui_font(theme.FONT_BODY))
        self.feedback.setProperty("muted", True)
        header.title.setFixedWidth(header.title.fontMetrics().horizontalAdvance("Friends") + 8)
        header.add_action(self.feedback)
        self.feedback.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.identity = _action("", lambda: self._copy_name(self.sync.username), icon="copy")
        self.identity.setToolTip("Copy my Wisc username")
        self.status = LauncherComboBox(height=theme.BUTTON_HEIGHT, min_width=122)
        self.status.setAccessibleName("My availability")
        self.status.addItems(["Online", "Away", "Invisible"])
        self.status.activated.connect(lambda: self.sync.act("sync", status=self.status.currentText().lower()))
        self.add = _action("Add friend", self._add_friend, primary=True, icon="user-plus")
        for control in (self.identity, self.status, self.add):
            header.add_action(control)
        outer.addWidget(header)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)
        self.gate = AccountAccessView("", "")
        self.gate.action.clicked.connect(self._gate_clicked)
        self.pages.addWidget(self.gate)
        self.main = QWidget()
        self.pages.addWidget(self.main)
        layout = QHBoxLayout(self.main)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.PAGE_SPACING)
        layout.addWidget(self._roster())
        panel = GlassPanel()
        layout.addWidget(panel, 1)
        body = QVBoxLayout(panel)
        body.setContentsMargins(20, 18, 20, 18)
        self.detail = QStackedWidget()
        body.addWidget(self.detail)
        self.detail.addWidget(self._invite())
        self.detail.addWidget(self._conversation())
        self.detail.addWidget(self._relationship())
        self.sync.received.connect(self._receive)
        self.sync.failed.connect(self._failed)
        self.sync.reset.connect(self._reset)
        self.sync.busy.connect(self._set_busy)
        self.sync.seen.connect(self._render_list)
        QApplication.instance().applicationStateChanged.connect(self._read)
        self.apply_theme(colors)
        self._reset()

    def _roster(self) -> QWidget:
        panel = GlassPanel()
        panel.setFixedWidth(352)
        column = QVBoxLayout(panel)
        column.setContentsMargins(14, 14, 14, 14)
        column.setSpacing(12)
        self.search = GlassLineEdit(search_icon=True)
        self.search.setFixedHeight(theme.BUTTON_HEIGHT)
        self.search.setPlaceholderText("Find a friend")
        self.search.setAccessibleName("Find a friend")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._render_list)
        self.search.returnPressed.connect(self._open_match)
        column.addWidget(self.search)
        self.tabs = SlidingTabBar()
        self.group = QButtonGroup(self)
        for i, title in enumerate(("All", "Online", "Requests", "Blocked")):
            button = QPushButton(title)
            button.setObjectName("tab")
            button.setCheckable(True)
            button.setFixedHeight(theme.SEGMENT_HEIGHT)
            button.setChecked(i == 0)
            self.group.addButton(button, i)
            self.tabs.add_tab(button)
        self.group.idClicked.connect(self._change_filter)
        column.addWidget(self.tabs)
        self.count = text_label("", theme.FONT_BODY, muted=True)
        self.count.setFont(theme.ui_font(theme.FONT_BODY, bold=True, family=theme.WINDOWS_FONT_FAMILY))
        summary = QHBoxLayout()
        summary.setContentsMargins(2, 0, 0, 0)
        summary.setSpacing(theme.TOOLBAR_GAP)
        summary.addWidget(self.count, 1)
        self.unread = _action("Unread 0", self._render_list)
        self.unread.setFont(theme.ui_font(theme.FONT_BODY, bold=True, family=theme.WINDOWS_FONT_FAMILY))
        self.unread.setFixedHeight(theme.SEGMENT_HEIGHT)
        self.unread.setCheckable(True)
        summary.addWidget(self.unread)
        column.addLayout(summary)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("friendsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        enable_smooth_scroll(self.scroll)
        content = QWidget()
        content.setObjectName("friendsContent")
        self.list = QVBoxLayout(content)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(theme.CONTENT_ROW_GAP)
        self.list.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)
        self.scroll.verticalScrollBar().valueChanged.connect(lambda: self._head_timer.start())
        self.scroll.verticalScrollBar().rangeChanged.connect(self._sync_list_margin)
        attach_top_fade(self.scroll)
        attach_bottom_fade(self.scroll, hide_at_end=True)
        column.addWidget(self.scroll, 1)
        return panel

    def _invite(self) -> QWidget:
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setSpacing(14)
        column.addStretch()
        column.addWidget(empty_state_icon("user-plus", theme.TEXT, size=48))
        for label in (text_label("Add a friend", theme.FONT_PLAYER, bold=True),
                      text_label("Enter a Wisc username.", theme.FONT_LABEL, muted=True)):
            column.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)
        fields = QWidget()
        fields.setFixedWidth(410)
        form = QHBoxLayout(fields)
        form.setContentsMargins(0, 6, 0, 0)
        self.invite = _field("Wisc username")
        self.invite.returnPressed.connect(self._request)
        self.invite.textChanged.connect(self._invite_changed)
        self.request = _action("Send request", self._request, primary=True, icon="arrow-right")
        form.addWidget(self.invite, 1)
        form.addWidget(self.request)
        column.addWidget(fields, 0, Qt.AlignmentFlag.AlignHCenter)
        self.invite_note = text_label("", theme.FONT_BODY)
        self.invite_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(self.invite_note)
        column.addStretch()
        return panel

    def _conversation(self) -> QWidget:
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(theme.TOOLBAR_GAP)
        self.avatar = QLabel()
        self.avatar.setFixedSize(44, 44)
        top.addWidget(self.avatar)
        top.addSpacing(4)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.name = text_label("", theme.FONT_SECTION_HEADING, bold=True)
        self.subtitle = text_label("", theme.FONT_BODY, muted=True)
        self.subtitle.setProperty("friendSelected", False)
        titles.addWidget(self.name)
        titles.addWidget(self.subtitle)
        top.addLayout(titles, 1)
        self.find_button = _icon_action("search", "Find in conversation (Ctrl+F)", self._toggle_find)
        top.addWidget(self.find_button)
        self.copy_peer = _icon_action("copy", "Copy username", lambda: self._copy_name(self.name.text()))
        top.addWidget(self.copy_peer)
        self.more = _icon_action("more-horizontal", "Friend options", self._menu)
        top.addWidget(self.more)
        column.addLayout(top)
        column.addWidget(HorizontalDivider())
        self.find_bar = QWidget()
        find_layout = QHBoxLayout(self.find_bar)
        find_layout.setContentsMargins(0, 0, 0, 0)
        self.find = GlassLineEdit(search_icon=True)
        self.find.setFixedHeight(theme.BUTTON_HEIGHT)
        self.find.setPlaceholderText("Search loaded messages")
        self.find.setAccessibleName("Search loaded messages")
        self.find.textChanged.connect(self._find_matches)
        self.find.returnPressed.connect(lambda: self._step_match(1))
        self.match_count = text_label("", theme.FONT_BODY, muted=True)
        self.prev_match = _icon_action("arrow-left", "Previous match", lambda: self._step_match(-1))
        self.next_match = _icon_action("arrow-right", "Next match", lambda: self._step_match(1))
        find_layout.addWidget(self.find, 1)
        for item in (self.match_count, self.prev_match, self.next_match,
                     _icon_action("close", "Close search (Esc)", self._toggle_find)):
            find_layout.addWidget(item)
        self.find_bar.hide()
        column.addWidget(self.find_bar)
        QShortcut(QKeySequence("Escape"), self.find_bar).activated.connect(self._toggle_find)
        self._matches: list[tuple[int, int]] = []
        self._body_blocks: dict[int, str] = {}
        self._match_index = 0
        self.prev_match.setEnabled(False)
        self.next_match.setEnabled(False)
        self.earlier = _action("Earlier messages", self._earlier)
        column.addWidget(self.earlier, 0, Qt.AlignmentFlag.AlignHCenter)
        self.history = _ChatHistory()
        self.history.setObjectName("friendsHistory")
        self.history.setAccessibleName("Conversation")
        self.history.setOpenLinks(False)
        self.history.setFont(theme.ui_font(theme.FONT_ROW_TITLE, family=theme.WINDOWS_FONT_FAMILY))
        self.history.document().setDefaultStyleSheet(f'p {{ font-family: "{theme.WINDOWS_FONT_FAMILY}" }}')
        self.history.document().setDocumentMargin(6)
        self.history.viewport().setAutoFillBackground(False)
        enable_smooth_scroll(self.history)
        self.history.verticalScrollBar().valueChanged.connect(self._read)
        self.history.verticalScrollBar().rangeChanged.connect(self._read)
        self._history_top_fade = attach_top_fade(self.history)
        self._history_bottom_fade = attach_bottom_fade(self.history, hide_at_end=True)
        column.addWidget(self.history, 1)
        self.hint = text_label("", theme.FONT_SUBHEADING, bold=True, muted=True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        column.addWidget(self.hint, 1)
        self.latest = GlassButton("Jump to latest", self.history, opacity=0.88)
        self.latest.setFixedHeight(theme.BUTTON_HEIGHT)
        self.latest.setCursor(Qt.CursorShape.PointingHandCursor)
        self.latest.clicked.connect(self._jump_latest)
        self.latest.hide()
        self.history.set_latest_button(self.latest)
        self.unsent = QWidget()
        recovery = QHBoxLayout(self.unsent)
        recovery.setContentsMargins(0, 0, 0, 0)
        self.unsent_count = text_label("", theme.FONT_BODY, muted=True)
        recovery.addWidget(self.unsent_count, 1)
        recovery.addWidget(_action("Retry", lambda: self.sync.resolve_failed(self.peer, True), icon="rotate-ccw"))
        recovery.addWidget(_action("Discard", lambda: self.sync.resolve_failed(self.peer, False)))
        self.unsent.hide()
        column.addWidget(self.unsent)
        composer = QHBoxLayout()
        composer.setSpacing(theme.TOOLBAR_GAP)
        self.input = _field("Message")
        self.input.setMaxLength(1000)
        self.input.returnPressed.connect(self._send)
        self.input.textChanged.connect(self._can_send)
        self.input.textEdited.connect(self._edited)
        self.send = _action("Send", self._send, primary=True, icon="arrow-right")
        composer.addWidget(self.input, 1)
        self.remaining = text_label("", theme.FONT_DETAIL, muted=True)
        composer.addWidget(self.remaining)
        composer.addWidget(self.send)
        column.addLayout(composer)
        return panel

    def _relationship(self) -> QWidget:
        panel = QWidget()
        column = QVBoxLayout(panel)
        column.setSpacing(12)
        column.addStretch()
        self.profile_head = QLabel()
        self.profile_head.setFixedSize(80, 80)
        self.profile_name = text_label("", theme.FONT_PLAYER, bold=True)
        self.profile_note = text_label("", theme.FONT_LABEL, muted=True)
        for widget in (self.profile_head, self.profile_name, self.profile_note):
            column.addWidget(widget, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addSpacing(8)
        choices = QHBoxLayout()
        choices.addStretch()
        self.choices = {}
        for action, title in (("accept", "Accept"), ("decline", "Decline"), ("cancel", "Cancel request"),
                              ("block", "Block"), ("unblock", "Unblock")):
            icon = {"accept": "check", "decline": "close"}.get(action, "")
            button = _action(title, lambda _, a=action: self._manage(a), primary=action == "accept", icon=icon)
            button.hide()
            choices.addWidget(button)
            self.choices[action] = button
        choices.addStretch()
        column.addLayout(choices)
        column.addStretch()
        return panel

    def _reset(self) -> None:
        self.heads.clear(reuse_disk=True)
        self._head_timer.stop()
        self.peer = ""
        self._loaded = False
        self.messages.clear()
        self._body_blocks.clear()
        self.drafts.clear()
        self._typing.stop()
        self._typing_delay.stop()
        self.unsent.hide()
        self._notice.stop()
        self.feedback.setText("")
        self.input.clear()
        self.invite.clear()
        self.history.clear()
        self._close_find()
        self.latest.hide()
        self.unread.setChecked(False)
        self.search.clear()
        self.name.clear()
        self.subtitle.clear()
        self.hint.clear()
        self.avatar.clear()
        self.profile_head.clear()
        self.profile_name.clear()
        self.profile_note.clear()
        self.input.setPlaceholderText("Message")
        self.earlier.hide()
        self.group.button(0).setChecked(True)
        self._set_busy(False)
        self._gate()
        self._render_list()
        self.detail.setCurrentIndex(0)

    def _gate(self) -> None:
        ready = bool(self.sync.status)
        self.pages.setCurrentWidget(self.main if ready else self.gate)
        for widget in (self.identity, self.status, self.add):
            widget.setVisible(ready)
        self.identity.setText(f"@{self.sync.username}")
        if ready:
            self.status.setCurrentText(self.sync.status.title())
        elif self.sync.account_id:
            self.gate.heading.setText("Friends unavailable" if self.sync.error else "Connecting to Friends…")
            self.gate.description.setText(self.sync.error or "Checking your Wisc account.")
            self.gate.action.setText("Retry")
            bind_button_icon(self.gate.action, "rotate-ccw")
            self.gate.action.setVisible(bool(self.sync.error))
        else:
            self.gate.heading.setText("Friends are locked")
            self.gate.description.setText("Sign in with a Wisc account to add friends and chat.")
            self.gate.action.setText("Go to Accounts")
            bind_button_icon(self.gate.action, "user-plus")
            self.gate.action.show()

    def _gate_clicked(self) -> None:
        if self.sync.account_id:
            self.sync.error = ""
            self._gate()
            self.sync.refresh()
        else:
            self.accounts_requested.emit()

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for control in (self.status, self.earlier, self.more, *self.choices.values()):
            control.setEnabled(not busy)
        self._invite_changed()
        self._can_send()

    def _can_send(self) -> None:
        self.send.setEnabled(bool(self.input.text().strip()))
        left = self.input.maxLength() - len(self.input.text().encode("utf-16-le", "surrogatepass")) // 2
        self.remaining.setVisible(left <= 100 and bool(self.peer))
        self.remaining.setText(str(left))

    def _notice_text(self, message: str) -> None:
        self.feedback.setText(message)
        self._notice.start()

    def _failed(self, message: str) -> None:
        self._gate()
        if self.sync.status:
            self._notice_text(message)
        if self.sync.error:
            self._render_list()
            self._details()

    def _receive(self, payload: dict, messages: list) -> None:
        self._gate()
        if not self._notice.isActive() or self.feedback.text().startswith("Can’t reach"):
            self.feedback.setText("")
        action, peer = payload["action"], payload.get("peer")
        for saved in list(self.drafts):
            if self.sync.people.get(saved, {}).get("state") != "friend":
                self.drafts.pop(saved, None)
        if peer == self.peer and "before" not in payload and any(not m["mine"] for m in messages):
            self._typing.stop()
        if self.peer and self.sync.people.get(self.peer, {}).get("state") != "friend" and self.sync.thread:
            self._select("")
        if self.peer and self.peer not in self.sync.people:
            self._select("")
        if action == "request":
            target = payload["username"].lower()
            if self._invite_name().lower() == target:
                self.invite.clear()
                if not self.peer:
                    self._show_filter(2)
                    sent = next((p for p in self.sync.people.values()
                                 if p["state"] == "outgoing" and p["username"].lower() == target), None)
                    if sent:
                        self._select(sent["id"])
                        self.scroll.ensureWidgetVisible(self.rows[sent["id"]])
            self._notice_text("Friend request sent")
        elif self.peer and self.sync.people[self.peer]["state"] == "friend" and not self.sync.thread:
            self.feedback.setText("")
            self._show_filter(0)
            self._select(self.peer)
        elif action in ("remove", "block", "unblock", "decline", "cancel") and peer == self.peer:
            self._select("")
        self._render_list()
        self._invite_changed()
        self._details()
        if peer == self.peer and self.sync.thread and action in ("sync", "send"):
            self._loaded = True
            earlier = "before" in payload
            initial = not (earlier or "after" in payload)
            if initial or earlier:
                self.earlier.setVisible(len(messages) == 50)
            if messages:
                merged = {int(m["id"]): m for m in self.messages + messages}
                self.messages = [merged[k] for k in sorted(merged)]
                self.sync.thread["after"] = self.messages[-1]["id"]
                self._render_history(earlier)
                if not earlier and len(messages) == 50 and not initial:
                    self.sync.refresh()
            elif action == 'send':
                self._render_history()
            if not self.messages:
                self.hint.setText("No messages yet. Say hello!")
            self._read()

    def _show_filter(self, index: int) -> None:
        self.group.button(index).setChecked(True)
        self._change_filter()

    def _change_filter(self) -> None:
        self.unread.setChecked(False)
        self.search.clear()
        self._render_list()
        self.scroll.verticalScrollBar().setValue(0)

    def _sync_list_margin(self, _min: int = 0, maximum: int = 0) -> None:
        self.list.setContentsMargins(0, 0, 6 if maximum > 0 else 0, 0)

    def _render_list(self) -> None:
        index = self.group.checkedId()
        query = self.search.text().strip().lstrip("@").lower()
        people = list(self.sync.people.values())
        friends = [p for p in people if p["state"] == "friend"]
        online = [p for p in friends if p["status"] != "offline" and not self.sync.error]
        incoming = [p for p in people if p["state"] == "incoming"]
        sent = [p for p in people if p["state"] == "outgoing"]
        blocked = [p for p in people if p["state"] == "blocked"]
        self.group.button(2).setText(f"Requests ({len(incoming)})" if incoming else "Requests")
        QTimer.singleShot(0, self.tabs.sync_active)
        group = (friends, online, incoming + sent, blocked)[index]
        self.unread.setVisible(index < 2)
        self.unread.setText(f"Unread {sum(bool(p['unread']) for p in group)}")
        only_unread = index < 2 and self.unread.isChecked()
        if only_unread:
            group = [p for p in group if p["unread"]]
        if index < 2:
            group.sort(key=lambda p: (not p["unread"], p["status"] == "offline", p["username"].lower()))
        group = [p for p in group if query in p["username"].lower()]
        matches = "1 match" if len(group) == 1 else f"{len(group)} matches"
        total = "1 friend" if len(friends) == 1 else f"{len(friends)} friends"
        self.count.setText(matches if query else (
            f"{total} · {len(online)} online", f"{len(online)} online",
            f"{len(incoming)} received · {len(sent)} sent", f"{len(blocked)} blocked")[index])
        self.count.setVisible(index != 2 or bool(query) or not group)
        self._head_timer.start()
        drafts = frozenset(uid for uid, draft in self.drafts.items() if draft.strip())
        failed = frozenset(m['peer'] for m in self.sync.outbox if m['failed'])
        key = (group, index, query, self.peer, self.sync.error, only_unread, drafts, failed)
        if key == self._last_list:
            return
        self._last_list = key
        while self.list.count():
            item = self.list.takeAt(0).widget()
            if item is not None:
                item.hide()
                item.deleteLater()
        self.rows.clear()
        self._faces.clear()
        if not group:
            title = "No matches" if query else ("No friends yet", "No friends online", "No pending requests", "No blocked players")[index]
            if only_unread and not query:
                title = "You’re all caught up"
            self.list.addSpacing(20)
            self.list.addWidget(empty_state_icon("search" if query else "friends"))
            self.list.addWidget(text_label(title, theme.FONT_LABEL, muted=True), 0, Qt.AlignmentFlag.AlignHCenter)
        previous = None
        for person in group:
            uid = person["id"]
            if index == 2 and previous != person["state"]:
                previous = person["state"]
                title = f"Received ({len(incoming)})" if previous == "incoming" else f"Sent ({len(sent)})"
                self.list.addWidget(text_label(title, theme.FONT_LABEL, bold=True))
            state = self._description(person)
            row = GlassButton()
            row.setFixedHeight(60)
            row.setAccessibleName(f"{person['username']}, {state}")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setCheckable(True)
            row.setChecked(uid == self.peer)
            row.clicked.connect(lambda _, key=uid: self._select(key))
            layout = QHBoxLayout(row)
            layout.setContentsMargins(12, 7, 12, 9)
            layout.setSpacing(12)
            face = QLabel()
            face.setFixedSize(36, 36)
            self._faces[uid] = face
            face.setPixmap(self.heads.face(person, face.width()))
            layout.addWidget(face)
            column = QVBoxLayout()
            column.setSpacing(2)
            column.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            username = ElidedLabel(person["username"])
            username.setFont(theme.ui_font(theme.FONT_ROW_TITLE, bold=True))
            column.addWidget(username)
            description = text_label(state, theme.FONT_BODY, muted=uid != self.peer)
            description.setProperty("available", person["status"] == "online" and not self.sync.error)
            column.addWidget(description)
            layout.addLayout(column, 1)
            selected = uid == self.peer
            if uid in failed and not selected:
                layout.addWidget(text_label("Not sent", theme.FONT_DETAIL, muted=True))
            elif person["unread"]:
                dot = QLabel()
                dot.setFixedSize(8, 8)
                dot.setToolTip("Unread messages")
                dot_color = self.colors["btn_primary_text"] if selected else self.colors["btn_primary"]
                dot.setStyleSheet(f"background: {dot_color}; border-radius: 4px;")
                layout.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            elif self.drafts.get(uid, "").strip() and not selected:
                layout.addWidget(text_label("Draft", theme.FONT_DETAIL, muted=True), 0, Qt.AlignmentFlag.AlignVCenter)
            for label in (username, description):
                label.setProperty("friendSelected", selected)
            self.rows[uid] = row
            self.list.addWidget(row)

    def _load_heads(self) -> None:
        if not self.main.isVisible():
            return
        keys = [uid for uid, row in self.rows.items() if uid != self.peer and not row.visibleRegion().isEmpty()]
        if self.peer:
            keys.insert(0, self.peer)
        self.heads.show_people([self.sync.people[uid] for uid in keys if uid in self.sync.people])

    def _update_head(self, uid: str) -> None:
        person = self.sync.people.get(uid)
        if not person:
            return
        if uid in self._faces:
            self._faces[uid].setPixmap(self.heads.face(person, self._faces[uid].width()))
        if self.peer == uid:
            if person["state"] == "friend":
                self.avatar.setPixmap(self.heads.face(person, 44))
            else:
                self.profile_head.setPixmap(self.heads.face(person, 80))

    def _open_match(self) -> None:
        if self.rows:
            self._select(next(iter(self.rows)))

    def _description(self, person: dict) -> str:
        if person["state"] in _RELATIONS:
            return _RELATIONS[person["state"]]
        if self.sync.error:
            return "Status unknown"
        return person["status"].title()

    def _select(self, peer: str) -> None:
        if peer and peer not in self.sync.people:
            return
        if peer and self.peer == peer and (self.sync.thread or self.sync.people[peer]["state"] != "friend"):
            if peer in self.rows:
                self.rows[peer].setChecked(True)
            if self.sync.thread:
                self.input.setFocus()
            return
        if self.sync.thread and self.sync.people.get(self.peer, {}).get("state") == "friend":
            self.drafts[self.peer] = self.input.text()
        self._typing.stop()
        self._typing_delay.stop()
        self.peer = peer
        self._loaded = False
        self.sync.thread.clear()
        self.messages.clear()
        self._body_blocks.clear()
        self._close_find()
        self.latest.hide()
        self.history.clear()
        self.earlier.hide()
        self.input.setText(self.drafts.get(peer, ""))
        if not peer:
            self.detail.setCurrentIndex(0)
        self._render_list()
        self._details()
        if peer and self.sync.people[peer]["state"] == "friend":
            self.sync.thread["peer"] = peer
            self._render_history()
            self.input.setFocus()
            self.sync.refresh()

    def _details(self) -> None:
        person = self.sync.people.get(self.peer)
        if not person:
            return
        state = person["state"]
        self._update_head(self.peer)
        if state != "friend":
            self.detail.setCurrentIndex(2)
            self.profile_name.setText(person["username"])
            self.profile_note.setText({"incoming": "Incoming friend request",
                                       "outgoing": "Friend request sent",
                                       "blocked": "Blocked"}[state])
            actions = {"incoming": ("accept", "decline", "block"), "outgoing": ("cancel",),
                       "blocked": ("unblock",)}[state]
            for action, button in self.choices.items():
                button.setVisible(action in actions)
            return
        self.detail.setCurrentIndex(1)
        self.name.setText(person["username"])
        typing = self._typing.isActive() and not self.sync.error
        self.subtitle.setText("Typing…" if typing else self._description(person))
        available = typing or (person["status"] == "online" and not self.sync.error)
        self.subtitle.setProperty("available", available)
        self.subtitle.setProperty("muted", not available)
        self.subtitle.style().unpolish(self.subtitle)
        self.subtitle.style().polish(self.subtitle)
        self.input.setPlaceholderText(f"Message @{person['username']}")
        has_messages = bool(self.messages or self._outgoing())
        self.history.setVisible(has_messages)
        self.hint.setVisible(not has_messages)
        self.hint.setText(self.sync.error or ("No messages yet. Say hello!" if self._loaded else "Loading conversation…"))

    def _add_friend(self) -> None:
        self._select("")
        self.invite.setFocus()

    def _copy_name(self, username: str) -> None:
        QApplication.clipboard().setText(username)
        self._notice_text(f"Copied @{username}")

    def _invite_name(self) -> str:
        return self.invite.text().strip().removeprefix("@")

    def _invite_changed(self) -> None:
        username = self._invite_name()
        existing = next((p for p in self.sync.people.values() if p["username"].lower() == username.lower()), None)
        note = ""
        if username and not is_valid_username(username):
            note = "Use 3–16 letters, numbers or underscores."
        elif username and username.lower() == self.sync.username.lower():
            note = "Enter another player’s username."
        elif existing:
            note = {"friend": "You’re already friends.", "incoming": "They’ve already sent you a request.",
                    "outgoing": "Your request is pending.", "blocked": "Unblock this player first."}[existing["state"]]
        self.invite_note.setText(note)
        self.request.setEnabled(bool(username) and not note and not self._busy)

    def _request(self) -> None:
        if self.request.isEnabled():
            self.sync.act("request", username=self._invite_name())

    def _menu(self) -> None:
        peer = self.peer
        menu = GlassMenu(self)
        remove = menu.addAction("Remove friend")
        block = menu.addAction("Block")
        selected = menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()
        if peer == self.peer and selected in (remove, block):
            self._manage("remove" if selected == remove else "block")

    def _manage(self, action: str) -> None:
        peer = self.peer
        if action in ("remove", "block"):
            person = self.sync.people[peer]
            message = "They won’t be able to send you requests." if action == "block" else "You’ll need a new request to reconnect."
            if person["state"] == "friend":
                message = "This deletes the conversation for both of you. " + message
            if not MessageDialog.confirm(self, f"{action.title()} @{person['username']}?", message, action=action.title()):
                return
        if peer and peer == self.peer:
            self.sync.act(action, peer=peer)

    def _edited(self, text: str) -> None:
        if not text.strip():
            self._typing_delay.stop()
        elif not self._typing_delay.isActive():
            self._typing_delay.start()

    def _show_typing(self, peer: str) -> None:
        if self.isVisible() and peer == self.peer and self.sync.thread:
            self._typing.start()
            self._details()

    def _outgoing(self) -> list[dict]:
        return [m for m in self.sync.outbox if m['peer'] == self.peer]

    def _delivery(self, peer: str) -> None:
        self._render_list()
        if peer == self.peer:
            self._render_history()

    def _send(self) -> None:
        body = self.input.text().strip()
        if not body or not self.sync.thread or not self.sync.account_id:
            return
        self._typing_delay.stop()
        self.sync.act("send", body=body, nonce=str(uuid4()), **self.sync.thread)
        self.input.clear()
        self.drafts.pop(self.peer, None)
        self.input.setFocus()
        self._render_history(sent=True)

    def _earlier(self) -> None:
        if self.messages:
            self.sync.act("sync", peer=self.peer, before=self.messages[0]["id"])

    def _toggle_find(self) -> None:
        if self.find_bar.isHidden():
            self.focus_search()
        else:
            self._close_find()
            self.input.setFocus()
            self._read()

    def _close_find(self) -> None:
        if self.find.text():
            self.find.clear()
        self.find_bar.hide()
        self._matches.clear()

    def _find_matches(self, *, keep: tuple[str, int] | None = None) -> None:
        query = self.find.text().strip()
        self._matches.clear()
        selected = None
        if query:
            doc = self.history.document()
            cursor = doc.find(query)
            while not cursor.isNull():
                message_id = self._body_blocks.get(cursor.blockNumber())
                if message_id:
                    if keep == (message_id, cursor.positionInBlock()):
                        selected = len(self._matches)
                    self._matches.append((cursor.selectionStart(), cursor.selectionEnd()))
                cursor = doc.find(query, cursor)
        for button in (self.prev_match, self.next_match):
            button.setEnabled(len(self._matches) > 1)
        if self._matches:
            self._match_index = len(self._matches) - 1 if selected is None else selected
            self._step_match(0)
        else:
            self.match_count.setText("No matches" if query else "")
            cursor = self.history.textCursor()
            cursor.clearSelection()
            self.history.setTextCursor(cursor)

    def _step_match(self, step: int) -> None:
        if self._matches:
            self._match_index = (self._match_index + step) % len(self._matches)
            self.match_count.setText(f"{self._match_index + 1} of {len(self._matches)}")
            start, end = self._matches[self._match_index]
            cursor = QTextCursor(self.history.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            self.history.setTextCursor(cursor)
            self.history.ensureCursorVisible()

    def _jump_latest(self) -> None:
        self._close_find()
        bar = self.history.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.input.setFocus()
        self._read()

    def _render_history(self, earlier: bool = False, sent: bool = False) -> None:
        bar = self.history.verticalScrollBar()
        position, maximum = bar.value(), bar.maximum()
        follow = sent or maximum - position < 8
        outgoing = self._outgoing()
        failed = sum(m['failed'] for m in outgoing)
        self.unsent_count.setText("1 message not sent" if failed == 1 else f"{failed} messages not sent")
        self.unsent.setVisible(bool(failed))
        self.unsent.parentWidget().layout().activate()
        if not self.messages and not outgoing:
            self._body_blocks.clear()
            self.history.clear()
            self.history.hide()
            self.hint.show()
            return
        if sent:
            self._close_find()
        cursor = self.history.textCursor()
        keep = (self._body_blocks.get(cursor.blockNumber(), ""), cursor.positionInBlock())
        self._body_blocks.clear()
        self.hint.hide()
        self.history.show()
        blocks = []
        bubble_blocks: dict[int, bool] = {}
        today = datetime.now().date()
        # A footer ends each group, so adjacent body blocks always share a sender.
        items = self.messages + outgoing
        stamps = [datetime.fromisoformat(m["sent_at"].replace("Z", "+00:00")).astimezone() for m in items]
        for index, item in enumerate(items):
            stamp = stamps[index]
            mine = item["mine"]
            align = "right" if mine else "left"
            margins = "margin-left:124px;margin-right:16px" if mine else "margin-left:16px;margin-right:124px"
            if not index or stamp.date() != stamps[index - 1].date():
                day = {0: "Today", 1: "Yesterday"}.get((today - stamp.date()).days, stamp.strftime("%d %b %Y"))
                blocks.append(f'<p align="center" style="margin-top:10px;font-size:{theme.FONT_DETAIL}px;color:{theme.MUTED}">{day}</p>')
            color = self.colors["btn_primary_text"] if mine else theme.TEXT
            block_idx = len(blocks)
            self._body_blocks[block_idx] = item["id"]
            bubble_blocks[block_idx] = mine
            blocks.append(f'<p align="{align}" style="margin-top:19px;{margins};color:{color};white-space:pre-wrap">{escape(item["body"])}</p>')
            if (index + 1 < len(items) and items[index + 1]["mine"] == mine
                    and bool(items[index + 1].get('failed')) == bool(item.get('failed'))
                    and stamps[index + 1].date() == stamp.date()
                    and abs(stamps[index + 1] - stamp) < timedelta(minutes=3)):
                continue
            state = "Not sent" if item.get("failed") else "Sending…" if "failed" in item else ""
            footer = f"{stamp:%H:%M}" + (f" &nbsp;·&nbsp; {state}" if state else "")
            blocks.append(f'<p align="{align}" style="margin-top:11px;margin-left:5px;margin-right:5px;'
                          f'font-size:{theme.FONT_BODY}px;color:{theme.MUTED}">{footer}</p>')
        bar.blockSignals(True)
        self.history.setHtml("".join(blocks))
        self.history.set_bubbles(bubble_blocks, self.colors["btn_primary"])
        bar.setValue(position + bar.maximum() - maximum if earlier else bar.maximum() if follow else position)
        bar.blockSignals(False)
        self._history_top_fade.sync()
        self._history_bottom_fade.sync()
        if self.find.text():
            self._find_matches(keep=keep)
        self._read()

    def _read(self) -> None:
        bar = self.history.verticalScrollBar()
        show_latest = bool(self.messages) and bar.maximum() - bar.value() > 60
        if show_latest:
            self.history.position_latest()
        self.latest.setVisible(show_latest)
        if show_latest:
            self.latest.raise_()
        if (self.messages and self.find_bar.isHidden() and self.isVisible()
                and not self.window().isMinimized() and self.window().isActiveWindow()
                and bar.value() == bar.maximum() and self.sync.thread):
            self.sync.thread["read"] = self.messages[-1]["id"]
            self.sync.mark_seen(self.peer)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.sync.visible = True
        self._details()
        self._head_timer.start()
        self.sync.refresh()

    def hideEvent(self, event) -> None:
        self._typing.stop()
        self._typing_delay.stop()
        self.sync.visible = False
        self.heads.show_people([])
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._head_timer.start()

    def focus_search(self) -> None:
        if self.sync.thread:
            self.find_bar.show()
            self.find.setFocus()
            self.find.selectAll()
            return
        self.search.setFocus()
        self.search.selectAll()

    def apply_theme(self, colors: dict[str, str]) -> None:
        self.colors = colors
        self.tabs.apply_theme(colors)
        refresh_themed_icons(self, colors)
        self._last_list = None
        self._render_list()
        self._render_history()
