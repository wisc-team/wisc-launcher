"""Wisc Account sign-in and management dialogs for the launcher."""

from __future__ import annotations

import re
from threading import Event
from typing import Any, Callable

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget,
)

from wisc.core.credentials import redact_credentials
from wisc.core.paths import ASSETS_DIR
from wisc.core.storage import get_account_storage_status
from wisc.services import wisc_auth
from wisc.ui import theme
from wisc.ui.account_welcome import ProviderBadge, account_field
from wisc.ui.components import (
    ElidedLabel, GlassButton, GlassLineEdit, GlassPanel, HorizontalDivider,
    enable_smooth_scroll, text_label,
)
from wisc.ui.icons import bind_button_icon
from wisc.ui.dialogs import LauncherDialog
from wisc.ui.tasks import LatestServiceTask, ServiceRunner


_EMAIL_PATTERN = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
_USERNAME_HINT = "Use 3–16 letters, numbers, or underscores."


def _valid_email(email: str) -> bool:
    return 5 <= len(email) <= 254 and _EMAIL_PATTERN.fullmatch(email) is not None


def _button(text: str, icon: str = "", *, primary: bool = False, quiet: bool = False) -> GlassButton:
    button = GlassButton(text, accented=primary)
    button.setFixedHeight(theme.SEGMENT_HEIGHT)
    button.setAutoDefault(False)
    if quiet:
        button.setObjectName("quiet")
    if icon:
        bind_button_icon(button, icon)
    return button


def _field(label: str, *, password: bool = False) -> GlassLineEdit:
    field = GlassLineEdit()
    field.setPlaceholderText(label)
    field.setAccessibleName(label)
    field.setFixedHeight(theme.BUTTON_HEIGHT)
    if password:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    return field


class _WiscDialog(LauncherDialog):
    def __init__(self, runner: ServiceRunner, title: str, width: int, parent: QWidget | None):
        super().__init__(title, parent, width=width)
        self._runner = runner
        self._task_token: int | None = None
        self._body = self.body
        self._title = self.title_label
        self._status = text_label("", theme.FONT_DETAIL)
        self._status.setWordWrap(True)
        self._status.hide()
        self._runner.closing.connect(self._runner_closing)

    @property
    def _busy(self) -> bool:
        return self._task_token is not None

    def _set_status(self, message: str = "") -> None:
        self._status.setText(message)
        self._status.setVisible(bool(message))

    def _run(self, operation: Callable[[], Any], status: str, success: Callable[[Any], None]) -> None:
        if self._busy:
            return

        def finish(result: Any) -> None:
            self._task_token = None
            self._set_status()
            self._sync_controls()
            success(result)

        def fail(error: Exception) -> None:
            self._task_token = None
            self._sync_controls()
            self._show_error(error)

        self._task_token = self._runner.submit(operation, finish, fail, foreground=True)
        self._set_status(status)
        self._sync_controls()

    def _sync_controls(self) -> None:
        raise NotImplementedError

    def _show_error(self, error: Exception) -> None:
        if isinstance(error, wisc_auth.WiscNetworkError):
            message = "Could not reach Wisc. Try again when you’re online."
        elif isinstance(error, wisc_auth.WiscAuthError):
            message = redact_credentials(str(error))
        else:
            message = "Wisc could not complete the request. Please try again."
        self._set_status(message)

    def reject(self) -> None:
        self._runner.cancel(self._task_token)
        self._task_token = None
        super().reject()

    def _runner_closing(self) -> None:
        super().reject()


class WiscLoginDialog(_WiscDialog):
    """Sign in, create an account, or request a password reset."""

    def __init__(
        self,
        runner: ServiceRunner,
        *,
        login_hint: str = "",
        expected_user_id: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(runner, "Sign in to Wisc", 440, parent)
        self.set_title_icon(ProviderBadge("wisc", 36))
        self._expected_user_id = expected_user_id
        self._mode = "sign_in"
        self._google_cancel: Event | None = None

        self._username = GlassLineEdit()
        self._username.textChanged.connect(self._username_changed)
        self._availability_status = text_label("", theme.FONT_DETAIL, muted=True)
        self._availability_status.setWordWrap(True)
        self._identifier = GlassLineEdit()
        self._identifier.setText(login_hint)
        self._email = GlassLineEdit()
        self._password = GlassLineEdit()
        self._password.setEchoMode(QLineEdit.EchoMode.Password)
        self._username.returnPressed.connect(self._email.setFocus)
        self._identifier.returnPressed.connect(self._password.setFocus)
        self._email.returnPressed.connect(self._email_returned)
        self._password.returnPressed.connect(self._submit)
        self._rows = {
            self._username: account_field(self._username, "Username"),
            self._identifier: account_field(self._identifier, "Username or email"),
            self._email: account_field(self._email, "Email"),
            self._password: account_field(self._password, "Password"),
        }
        self._body.addWidget(self._rows[self._username])
        self._body.addWidget(self._availability_status)
        self._body.addWidget(self._rows[self._identifier])
        self._body.addWidget(self._rows[self._email])
        self._body.addWidget(self._rows[self._password])

        self._body.addWidget(self._status)
        self._submit_button = _button("Sign in", primary=True)
        self._submit_button.setFixedHeight(theme.PRIMARY_BUTTON_HEIGHT)
        self._submit_button.clicked.connect(self._submit)
        self._body.addWidget(self._submit_button)

        self._alternative = QWidget()
        separator = QHBoxLayout(self._alternative)
        separator.setContentsMargins(0, 0, 0, 0)
        separator.addWidget(HorizontalDivider(), 1)
        separator.addWidget(text_label("or", theme.FONT_BODY, muted=True))
        separator.addWidget(HorizontalDivider(), 1)
        self._body.addWidget(self._alternative)
        self._google = _button("Continue with Google")
        self._google.setFixedHeight(theme.PRIMARY_BUTTON_HEIGHT)
        self._google.setIcon(QIcon(str(ASSETS_DIR / "icons" / "google-g.png")))
        self._google.clicked.connect(self._sign_in_google)
        self._body.addWidget(self._google)

        self._other_mode = self.add_footer_link("")
        self._other_mode.clicked.connect(self._switch_mode)
        self._forgot = self.add_footer_link("Forgot password?")
        self._forgot.clicked.connect(self._open_reset)
        self.footer.addStretch()
        self._cancel = self.add_footer_link("Cancel")
        self._cancel.clicked.connect(self.reject)

        self._availability = LatestServiceTask(runner)
        self._username_timer = QTimer(self)
        self._username_timer.setSingleShot(True)
        self._username_timer.setInterval(400)
        self._username_timer.timeout.connect(self._check_username)
        self.finished.connect(self._close_availability)
        self._set_mode("sign_in")

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        sign_in = mode == "sign_in"
        create = mode == "register"
        self._password.clear()
        self._set_status()
        if sign_in:
            title, action = "Sign in to Wisc", "Sign in"
        elif create:
            title, action = "Create a Wisc account", "Create account"
        else:
            title, action = "Reset your password", "Send reset link"
        self._title.setText(title)
        self.setWindowTitle(title)
        self._submit_button.setText(action)
        self._other_mode.setText("Create account" if sign_in else "Back to sign in")
        self._other_mode.setVisible(not sign_in or self._expected_user_id is None)
        self._forgot.setVisible(sign_in)
        self._rows[self._identifier].setVisible(sign_in)
        self._rows[self._username].setVisible(create)
        self._rows[self._email].setVisible(not sign_in)
        self._rows[self._password].setVisible(mode != "reset")
        self._password.setPlaceholderText("8–128 characters" if create else "")
        self._alternative.setVisible(mode != "reset")
        self._google.setVisible(mode != "reset")
        self._username_changed()
        if sign_in:
            (self._password if self._identifier.text() else self._identifier).setFocus()
        else:
            (self._username if create else self._email).setFocus()
        self._fit()

    def _email_returned(self) -> None:
        if self._mode == "reset":
            self._submit()
        else:
            self._password.setFocus()

    def _switch_mode(self) -> None:
        self._set_mode("register" if self._mode == "sign_in" else "sign_in")

    def _open_reset(self) -> None:
        identifier = self._identifier.text().strip()
        if _valid_email(identifier):
            self._email.setText(identifier)
        self._set_mode("reset")

    def _set_availability(self, message: str = "") -> None:
        self._availability_status.setText(message)
        self._availability_status.setVisible(bool(message))

    def _username_changed(self) -> None:
        self._username_timer.stop()
        self._availability.invalidate()
        if self._mode != "register":
            self._set_availability()
        else:
            self._set_availability(_USERNAME_HINT)
            if wisc_auth.is_valid_username(self._username.text()):
                self._username_timer.start()

    def _check_username(self) -> None:
        username = self._username.text().strip()
        self._set_availability("Checking availability…")
        self._availability.submit(
            lambda: wisc_auth.check_username_available(username),
            lambda result: self._set_availability(
                "Username available." if result.get("available")
                else str(result.get("reason") or "That username is unavailable.")
            ),
            lambda _error: self._set_availability("Could not check availability. You can still try to create the account."),
        )

    def _close_availability(self) -> None:
        self._username_timer.stop()
        self._availability.close()

    def _sync_controls(self) -> None:
        for control in (*self._rows, self._google, self._other_mode, self._forgot, self._submit_button):
            control.setEnabled(not self._busy)
        google_cancelable = self._google_cancel is not None and not self._google_cancel.is_set()
        self._cancel.setEnabled(not self._busy or google_cancelable)

    def _submit(self) -> None:
        if self._busy:
            return
        password = self._password.text()
        if self._mode == "sign_in":
            identifier = self._identifier.text().strip()
            if not identifier or not password:
                self._set_status("Enter your username or email and password.")
                return
            expected_user_id = self._expected_user_id
            self._run(
                lambda: wisc_auth.sign_in_wisc_password(identifier, password, expected_user_id=expected_user_id),
                "Signing in…",
                self._signed_in,
            )
            return

        email = self._email.text().strip()
        if self._mode == "register" and not wisc_auth.is_valid_username(self._username.text()):
            self._set_status()
            self._set_availability(_USERNAME_HINT)
            self._username.setFocus()
        elif not _valid_email(email):
            self._set_status("Enter a valid email address.")
            self._email.setFocus()
        elif self._mode == "reset":
            self._run(
                lambda: wisc_auth.forgot_password(email),
                "Requesting a reset link…",
                lambda _result: self._set_status("If a Wisc account uses this email, you’ll get a password reset link."),
            )
        elif not 8 <= len(password) <= 128:
            self._set_status("Use a password with 8–128 characters.")
            self._password.setFocus()
        else:
            username = self._username.text().strip()
            self._username_timer.stop()
            self._availability.invalidate()
            self._set_availability()
            self._run(
                lambda: wisc_auth.register_wisc_account(email, password, username),
                "Creating your account…",
                self._registered,
            )

    def _registered(self, result: dict) -> None:
        if result.get("requires_email_verification"):
            self._identifier.setText(self._email.text().strip())
            self._set_mode("sign_in")
            self._set_status("Check your email to verify your account, then sign in.")
        else:
            self._signed_in(result["account"])

    def _signed_in(self, _account: dict) -> None:
        self._google_cancel = None
        self._password.clear()
        self.accept()

    def _sign_in_google(self) -> None:
        if self._busy:
            return
        self._username_timer.stop()
        self._availability.invalidate()
        self._set_availability()
        self._google_cancel = cancel = Event()
        expected_user_id = self._expected_user_id
        self._run(
            lambda: wisc_auth.sign_in_wisc_google(cancel_event=cancel, expected_user_id=expected_user_id),
            "Waiting for browser sign-in…",
            self._signed_in,
        )

    def _show_error(self, error: Exception) -> None:
        self._google_cancel = None
        super()._show_error(error)

    def reject(self) -> None:
        if self._busy and self._google_cancel is not None:
            self._google_cancel.set()
        self._username_timer.stop()
        self._availability.close()
        super().reject()

    def _runner_closing(self) -> None:
        if self._google_cancel is not None:
            self._google_cancel.set()
        super()._runner_closing()


class WiscAccountManageDialog(_WiscDialog):
    """Manage one saved account's profile, devices, and sign-out."""

    account_changed = pyqtSignal()

    def __init__(self, runner: ServiceRunner, account: dict, *, parent: QWidget | None = None):
        super().__init__(runner, "Manage Wisc Account", 500, parent)
        self.set_title_icon(ProviderBadge("wisc", 36))
        self._account = account
        self._account_id = str(account["id"])
        self._online = False
        self._password_required = True
        self._confirming = False

        self._details = QWidget()
        details = QVBoxLayout(self._details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(theme.DIALOG_SPACING)

        account_card = GlassPanel(radius=theme.RADIUS_CARD)
        account_card.setProperty("insetGlassControls", True)
        card_layout = QVBoxLayout(account_card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(10)

        identity_row = QHBoxLayout()
        identity_row.setSpacing(10)
        identity_text = QVBoxLayout()
        identity_text.setContentsMargins(0, 0, 0, 0)
        identity_text.setSpacing(2)
        self._name = text_label("", theme.FONT_SUBHEADING, bold=True)
        self._email = text_label("", theme.FONT_BODY, muted=True)
        self._email.setWordWrap(True)
        identity_text.addWidget(self._name)
        identity_text.addWidget(self._email)
        identity_row.addLayout(identity_text, 1)

        self._sync = QLabel("Checking…")
        self._sync.setObjectName("badgePill")
        self._sync.setFixedHeight(theme.BADGE_PILL_HEIGHT)
        self._sync.setAlignment(Qt.AlignmentFlag.AlignCenter)
        identity_row.addWidget(self._sync, 0, Qt.AlignmentFlag.AlignTop)
        card_layout.addLayout(identity_row)

        card_layout.addWidget(HorizontalDivider())

        self._uuid = text_label("", theme.FONT_DETAIL, muted=True)
        self._uuid.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        uuid_row = QHBoxLayout()
        uuid_row.setSpacing(8)
        uuid_row.addWidget(text_label("Minecraft UUID", theme.FONT_DETAIL, muted=True))
        uuid_row.addStretch()
        uuid_row.addWidget(self._uuid)
        card_layout.addLayout(uuid_row)
        details.addWidget(account_card)

        self._refresh = _button("Refresh", "rotate-ccw", quiet=True)
        self._refresh.clicked.connect(self._load_details)
        self._add_detail_row(details, "Signed-in devices", self._refresh, heading=True)
        self._devices_scroll = QScrollArea()
        self._devices_scroll.setObjectName("contentScroll")
        self._devices_scroll.setWidgetResizable(True)
        self._devices_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._devices_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        enable_smooth_scroll(self._devices_scroll)
        device_host = QWidget()
        device_host.setObjectName("contentScrollBody")
        self._device_list = QVBoxLayout(device_host)
        self._device_list.setContentsMargins(0, 0, 0, 0)
        self._device_list.setSpacing(theme.CONTENT_ROW_GAP)
        self._devices_scroll.setWidget(device_host)
        details.addWidget(self._devices_scroll)
        self._device_status = text_label("Checking devices…", theme.FONT_DETAIL, muted=True)
        details.addWidget(self._device_status)
        self._devices: list[dict] = []
        self._body.addWidget(self._details)

        self._confirmation = QWidget()
        confirm = QVBoxLayout(self._confirmation)
        confirm.setContentsMargins(0, 0, 0, 0)
        confirm.setSpacing(theme.TOOLBAR_GAP)
        prompt = text_label("Type DELETE to permanently delete your account and its synced data.", theme.FONT_BODY)
        prompt.setWordWrap(True)
        confirm.addWidget(prompt)
        self._delete_text = _field("Type DELETE")
        self._delete_password = _field("Current password", password=True)
        for field in (self._delete_text, self._delete_password):
            field.textChanged.connect(self._sync_controls)
            confirm.addWidget(field)
        self._body.addWidget(self._confirmation)
        self._confirmation.hide()
        self._body.addWidget(self._status)

        self._delete = _button("Delete Account", "trash")
        self._delete.setFixedHeight(theme.BUTTON_HEIGHT)
        self._delete.clicked.connect(lambda: self._show_confirmation(True))
        self._sign_out = _button("Sign Out", "power")
        self._sign_out.setFixedHeight(theme.BUTTON_HEIGHT)
        self._sign_out.clicked.connect(self._sign_out_account)
        self._close = _button("Close", "close")
        self._close.setFixedHeight(theme.BUTTON_HEIGHT)
        self._close.clicked.connect(self.reject)
        self._confirm_delete = _button("Delete Account", "trash", primary=True)
        self._confirm_delete.setFixedHeight(theme.BUTTON_HEIGHT)
        self._confirm_delete.clicked.connect(self._delete_account)
        actions = QHBoxLayout()
        actions.setSpacing(theme.TOOLBAR_GAP)
        actions.addWidget(self._delete)
        actions.addStretch()
        actions.addWidget(self._sign_out)
        actions.addWidget(self._close)
        actions.addWidget(self._confirm_delete)
        self.footer.addLayout(actions)

        self._render_profile()
        self._devices_scroll.hide()
        self._confirm_delete.hide()
        self._load_details()

    @staticmethod
    def _add_detail_row(layout: QVBoxLayout, title: str, control: QWidget, *, heading: bool = False) -> None:
        row = QHBoxLayout()
        row.addWidget(text_label(title, theme.FONT_BODY, bold=heading))
        row.addStretch()
        row.addWidget(control)
        layout.addLayout(row)

    def _load_details(self) -> None:
        account_id = self._account_id
        self._run(lambda: wisc_auth.get_wisc_account_details(account_id), "Checking Wisc account…", self._details_loaded)

    def _details_loaded(self, result: dict) -> None:
        self._online = result["online"]
        self._password_required = result["password_required"]
        self._devices = [
            device for device in result["devices"]
            if isinstance(device, dict) and device.get("id") and not device.get("revoked_at")
        ]
        if result["account"]:
            self._update_account(result["account"])
        self._render_online_state()

    def _update_account(self, account: dict) -> None:
        fields = ("username", "email", "mc_uuid", "skin_model", "badges", "wisc_session_issue")
        changed = any(self._account.get(field) != account.get(field) for field in fields)
        self._account = account
        self._render_profile()
        if changed:
            self.account_changed.emit()

    def _render_profile(self) -> None:
        self._name.setText("@" + str(self._account.get("username") or "Player"))
        self._email.setText(str(self._account.get("email") or "Email unavailable"))
        self._uuid.setText(str(self._account.get("mc_uuid") or "Unavailable"))

    def _render_online_state(self) -> None:
        if self._online:
            self._sync.setText("Online")
        elif get_account_storage_status(self._account) in ("missing", "unknown"):
            self._sync.setText("Needs sign-in")
        else:
            self._sync.setText("Offline")
        self._sync.setProperty("active", self._online)
        self._sync.style().unpolish(self._sync)
        self._sync.style().polish(self._sync)
        self._render_devices()
        self._sync_controls()

    def _render_devices(self) -> None:
        while self._device_list.count():
            widget = self._device_list.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()

        if not self._online or not self._devices:
            self._devices_scroll.hide()
            self._device_status.setText("No signed-in devices." if self._online else "Device list unavailable.")
            self._device_status.show()
            return

        row_height = theme.BUTTON_HEIGHT + theme.CONTENT_ROW_GAP
        for device in self._devices:
            card = GlassPanel(radius=theme.RADIUS_CARD)
            card.setFixedHeight(row_height)
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 6, 10, 6)
            row.setSpacing(10)
            name = str(device.get("device_name") or "PC")
            label = ElidedLabel(name)
            label.setFont(theme.ui_font(theme.FONT_BODY, bold=True))
            row.addWidget(label, 1)
            if device.get("platform"):
                row.addWidget(text_label(str(device["platform"]).title(), theme.FONT_DETAIL, muted=True))
            if device.get("is_current"):
                badge = QLabel("This PC")
                badge.setObjectName("badgePill")
                badge.setProperty("active", True)
                badge.setFixedHeight(theme.BADGE_PILL_HEIGHT)
                badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                row.addWidget(badge)
            else:
                sign_out_pc = _button("Sign Out PC", "power")
                sign_out_pc.clicked.connect(lambda _checked=False, target=device["id"]: self._revoke_device(target))
                row.addWidget(sign_out_pc)
            self._device_list.addWidget(card)
        self._device_status.hide()
        visible_rows = min(3, len(self._devices))
        self._devices_scroll.setFixedHeight(visible_rows * row_height + (visible_rows - 1) * theme.CONTENT_ROW_GAP)
        self._devices_scroll.show()

    def _sync_controls(self) -> None:
        editable = self._online and not self._busy
        self._delete.setEnabled(editable)
        self._devices_scroll.setEnabled(editable)
        for control in (self._sign_out, self._refresh, self._close, self._delete_text, self._delete_password):
            control.setEnabled(not self._busy)
        self._confirm_delete.setEnabled(
            editable and self._delete_text.text() == "DELETE"
            and (not self._password_required or bool(self._delete_password.text()))
        )

    def _show_error(self, error: Exception) -> None:
        self._render_profile()
        if self._confirming and isinstance(error, wisc_auth.WiscInvalidCredentialsError):
            self._set_status("Current password is incorrect.")
            return
        if isinstance(error, (
            wisc_auth.WiscNetworkError, wisc_auth.WiscDeviceRevokedError,
            wisc_auth.WiscAccountBannedError, wisc_auth.WiscSessionExpiredError,
        )):
            self._online = False
            self._render_online_state()
            if not isinstance(error, wisc_auth.WiscNetworkError):
                self.account_changed.emit()
        super()._show_error(error)

    def _revoke_device(self, device_id: str) -> None:
        account_id = self._account_id

        def revoked(_result: None) -> None:
            self._devices = [device for device in self._devices if device["id"] != device_id]
            self._render_devices()
            self._set_status("PC signed out.")

        self._run(lambda: wisc_auth.sign_out_wisc_device(account_id, device_id), "Signing out PC…", revoked)

    def _show_confirmation(self, visible: bool) -> None:
        self._confirming = visible
        self._title.setText("Delete Wisc Account" if visible else self.windowTitle())
        self._details.setVisible(not visible)
        self._confirmation.setVisible(visible)
        self._confirm_delete.setVisible(visible)
        self._delete.setVisible(not visible)
        self._sign_out.setVisible(not visible)
        self._close.setText("Cancel" if visible else "Close")
        self._delete_text.clear()
        self._delete_password.clear()
        self._delete_password.setVisible(visible and self._password_required)
        self._set_status()
        self._sync_controls()
        self._fit()
        (self._delete_text if visible else self._delete).setFocus()

    def reject(self) -> None:
        super().reject()

    def _sign_out_account(self) -> None:
        account_id = self._account_id
        self._run(lambda: wisc_auth.sign_out_wisc_account(account_id), "Signing out…", self._account_removed)

    def _delete_account(self) -> None:
        if not self._confirm_delete.isEnabled():
            return
        account_id = self._account_id
        password = self._delete_password.text() if self._password_required else None
        self._run(lambda: wisc_auth.delete_wisc_account(account_id, password), "Deleting account…", self._account_removed)

    def _account_removed(self, removed: bool) -> None:
        if removed:
            self._delete_password.clear()
            self.account_changed.emit()
            self.accept()
        else:
            self._set_status("Could not remove the account from this PC.")
