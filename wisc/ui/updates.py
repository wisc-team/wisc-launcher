"""Qt launcher update controller, update review dialog, and release notes viewer."""

from __future__ import annotations

import time
from typing import Callable
from urllib.parse import urlparse

from PyQt6.QtCore import QObject, QPointF, QRectF, QUrl, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from wisc.core.paths import ASSETS_DIR
from wisc.core.storage import load_settings
from wisc.services import updates
from wisc.ui import theme as theme
from wisc.ui.components import GlassButton, GlassPanel, text_label
from wisc.ui.content import ContentMarkdown
from wisc.ui.icons import bind_button_icon, ui_pixmap
from wisc.ui.tasks import ServiceRunner


def open_url(url: str) -> None:
    try:
        raw = str(url).strip()
        parsed = urlparse(raw)
        if parsed.scheme in {"https", "http"}:
            QDesktopServices.openUrl(QUrl(raw))
    except Exception:
        pass


class _DraggableGlassWindow(QWidget):
    """Independent top-level frameless glass window with a draggable title bar."""

    def __init__(self, title: str, heading: str, width: int, height: int):
        super().__init__(None)
        self._drag_offset = None
        self.setWindowTitle(title)
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "icons" / "wisc.ico")))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumSize(520, 440)
        self.resize(width, height)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        panel = GlassPanel(radius=theme.RADIUS_PANEL, opacity=0.95)
        outer.addWidget(panel)

        self._body = QVBoxLayout(panel)
        self._body.setContentsMargins(24, 18, 24, 22)
        self._body.setSpacing(12)

        self._header = QWidget()
        header_row = QHBoxLayout(self._header)
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)
        header_row.addWidget(text_label(heading, theme.FONT_DIALOG_TITLE, bold=True))
        header_row.addStretch(1)

        close_x = GlassButton("")
        close_x.setFixedSize(theme.COMPACT_HEIGHT, theme.COMPACT_HEIGHT)
        close_x.setStyleSheet("padding: 0;")
        bind_button_icon(close_x, "close", size=theme.ICON_BTN)
        close_x.setToolTip("Close")
        close_x.setAccessibleName("Close")
        close_x.clicked.connect(self.close)
        header_row.addWidget(close_x)
        self._body.addWidget(self._header)

    def mousePressEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._header.geometry().contains(event.position().toPoint())
            and not isinstance(self.childAt(event.position().toPoint()), GlassButton)
        ):
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)


class _UpdateDialog(_DraggableGlassWindow):
    """Independent window for reviewing, downloading, or applying a launcher update."""

    def __init__(
        self,
        controller: "UpdateController",
        release: updates.Release,
        *,
        parent: QWidget | None = None,
    ):
        super().__init__(f"Wisc \u2014 Update v{release.version}", "Launcher Update", 560, 520)
        self._controller = controller
        self._release = release
        body = self._body

        version_row = QHBoxLayout()
        version_row.setSpacing(14)
        version_row.addWidget(
            text_label(f"Installed: {updates.version_label()}", theme.FONT_BODY, muted=True)
        )
        arrow_lbl = QLabel()
        arrow_lbl.setPixmap(ui_pixmap("arrow-right", theme.MUTED, theme.ICON_SM))
        version_row.addWidget(arrow_lbl)
        version_row.addWidget(
            text_label(f"New: v{release.version}", theme.FONT_BODY, bold=True)
        )
        version_row.addStretch(1)
        body.addLayout(version_row)

        ready = controller.phase == "ready"
        downloading = controller.phase == "downloading"
        can_apply = controller.service.can_apply() or controller.service.mock

        status_text = (
            "The update is verified and ready. Restart the launcher to finish."
            if ready
            else "Downloading the update in the background..."
            if downloading
            else "Download the new release while you continue using the launcher."
        )
        status_lbl = text_label(status_text, theme.FONT_BODY, muted=True)
        status_lbl.setWordWrap(True)
        body.addWidget(status_lbl)

        if not can_apply:
            hint_text = (
                "This installation is read-only. Download the update from GitHub or use your package manager."
                if controller.service.mode == "readonly"
                else "Running from source. Install a writable packaged release to use automatic updates."
            )
            note = text_label(
                hint_text,
                theme.FONT_DETAIL,
                muted=True,
            )
            note.setWordWrap(True)
            body.addWidget(note)
        elif controller.service.scope == "allusers":
            admin_hint = (
                "Linux will request administrator approval to install the update."
                if controller.service.mode == "deb"
                else "Windows will request administrator approval for setup."
            )
            note = text_label(
                admin_hint,
                theme.FONT_DETAIL,
                muted=True,
            )
            note.setWordWrap(True)
            body.addWidget(note)

        markdown = ContentMarkdown()
        markdown.set_accent(controller.accent)
        markdown.link_requested.connect(open_url)
        markdown.display(release.notes[:10000] if release.notes else "See the release page for full details.")
        body.addWidget(markdown, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        gh_btn = GlassButton("View on GitHub")
        gh_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
        bind_button_icon(gh_btn, "external-link", size=theme.ICON_BTN)
        gh_btn.clicked.connect(lambda: open_url(release.page_url))
        actions.addWidget(gh_btn)
        actions.addStretch(1)

        later_btn = GlassButton("Later")
        later_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
        later_btn.clicked.connect(self._later)
        actions.addWidget(later_btn)

        if ready:
            apply_btn = GlassButton("Restart now", accented=True)
            apply_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
            bind_button_icon(apply_btn, "refresh", size=theme.ICON_BTN)
            apply_btn.setEnabled(can_apply)
            apply_btn.clicked.connect(self._apply)
            actions.addWidget(apply_btn)
        elif downloading:
            cancel_btn = GlassButton("Cancel download")
            cancel_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
            bind_button_icon(cancel_btn, "close", size=theme.ICON_BTN)
            cancel_btn.clicked.connect(self._cancel_download)
            actions.addWidget(cancel_btn)
        else:
            dl_btn = GlassButton("Download update", accented=True)
            dl_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
            bind_button_icon(dl_btn, "download", size=theme.ICON_BTN)
            dl_btn.setEnabled(can_apply)
            dl_btn.clicked.connect(self._download)
            actions.addWidget(dl_btn)

        body.addLayout(actions)

    def _later(self) -> None:
        self._controller.later()
        self.close()

    def _download(self) -> None:
        self.close()
        self._controller.download()

    def _cancel_download(self) -> None:
        self._controller.cancel_download()
        self.close()

    def _apply(self) -> None:
        self.close()
        self._controller.apply()


class _ReleaseNotesDialog(_DraggableGlassWindow):
    """Independent What's New / Release Notes window."""

    def __init__(
        self,
        title_version: str,
        notes_text: str,
        page_url: str,
        accent: str,
        parent: QWidget | None = None,
    ):
        super().__init__(
            f"Wisc \u2014 What's New ({title_version})",
            f"What's New ({title_version})",
            560,
            500,
        )
        body = self._body

        markdown = ContentMarkdown()
        markdown.set_accent(accent)
        markdown.link_requested.connect(open_url)
        markdown.display(notes_text[:10000] or "See the release page for full details.")
        body.addWidget(markdown, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        gh_btn = GlassButton("Release Page")
        gh_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
        bind_button_icon(gh_btn, "external-link", size=theme.ICON_BTN)
        gh_btn.clicked.connect(lambda: open_url(page_url))
        actions.addWidget(gh_btn)
        actions.addStretch(1)

        close_btn = GlassButton("Close", accented=True)
        close_btn.setFixedHeight(theme.SEGMENT_HEIGHT)
        bind_button_icon(close_btn, "close", size=theme.ICON_BTN)
        close_btn.clicked.connect(self.close)
        actions.addWidget(close_btn)
        body.addLayout(actions)


class UpdateController(QObject):
    """Coordinates update checks, background downloads, dialogs, and restart handoff."""

    _STARTUP_RETRY_DELAYS_MS = (15_000, 45_000)

    state_changed = pyqtSignal(str, str)  # (phase, status_message)
    progress_changed = pyqtSignal(object, object, object)  # (label_or_none, value_0_1000, detail)
    ready_to_restart = pyqtSignal()

    def __init__(
        self,
        runner: ServiceRunner,
        *,
        parent_widget: Callable[[], QWidget | None],
        notify: Callable[[str, str, str | None], None],
        busy: Callable[[], bool],
        close_window: Callable[[], None],
        accent: str = theme.DEFAULT_ACCENT,
        service: updates.UpdateService | None = None,
    ):
        super().__init__()
        self.runner = runner
        self._parent_widget = parent_widget
        self.notify = notify
        self.busy = busy
        self._close_window = close_window
        self.accent = accent
        self.service = service or updates.UpdateService()
        self.release: updates.Release | None = self.service.prepared_release
        self.phase = "ready" if self.release else "idle"
        self.status_message = (
            f"v{self.release.version} is ready. Restart when convenient."
            if self.release
            else "Check for the latest launcher release."
        )
        self.applying = False
        self._closed = False
        self._notified: set[str] = set()
        self._check_token: int | None = None
        self._dl_token: int | None = None
        self._update_window: _UpdateDialog | None = None
        self._notes_window: _ReleaseNotesDialog | None = None
        self._startup_retry_index = 0
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(lambda: self.check(manual=False, fresh=True))

    def set_accent(self, accent: str) -> None:
        self.accent = accent

    def _set_state(self, phase: str, message: str) -> None:
        self.phase = phase
        self.status_message = message
        self.state_changed.emit(phase, message)

    def startup(self) -> None:
        if self._closed:
            return
        try:
            updates.acknowledge_startup()
        except updates.UpdateError as error:
            self.notify(str(error), "warning", "Updates")
        if self.phase == "ready" and self.release is not None:
            if self.service.should_notify(self.release.version):
                self._notified.add(self.release.version)
                self.notify(
                    f"Wisc v{self.release.version} is ready to install.",
                    "info",
                    "Launcher update",
                )
            QTimer.singleShot(0, self.ready_to_restart.emit)
            return
        settings = load_settings()
        if settings.get("check_updates_automatically", True) and self.phase == "idle":
            self._startup_retry_index = 0
            self._startup_timer.start(2500)

    def check(self, *, manual: bool = False, fresh: bool = False) -> None:
        if self._closed or self.phase in ("checking", "downloading", "handing_off"):
            return
        if manual:
            self._startup_retry_index = 0
            self._startup_timer.stop()
        if self.phase == "ready":
            if manual:
                self.show_dialog()
            return
        self._set_state("checking", "Checking for launcher updates...")

        def run_check():
            return self.service.check(manual=manual, fresh=fresh)

        def on_done(release: updates.Release | None) -> None:
            self._check_token = None
            if self._closed:
                return
            self._startup_retry_index = 0
            self.release = release
            if release is not None:
                auto_dl = (
                    (self.service.can_apply() or self.service.mock)
                    and load_settings().get("download_updates_automatically", True)
                )
                self._set_state("available", f"Update available: v{release.version}")
                if manual or (release.version not in self._notified and self.service.should_notify(release.version)):
                    self._notified.add(release.version)
                    note = (
                        f"Wisc v{release.version} is available. Downloading in the background..."
                        if auto_dl
                        else f"Wisc v{release.version} is available."
                    )
                    self.notify(note, "info", "Launcher update")
                if auto_dl:
                    self.download()
            else:
                self._set_state("idle", "You're up to date.")
                if manual:
                    self.notify("You're using the latest stable launcher release.", "success", "Updates")

        def on_fail(error: Exception) -> None:
            self._check_token = None
            if self._closed:
                return
            msg = str(error) if manual else "Update check unavailable. You can try again manually."
            self._set_state("idle", msg)
            if manual:
                self.notify(str(error), "warning", "Could not check for updates")
            elif (
                fresh
                and self._startup_retry_index < len(self._STARTUP_RETRY_DELAYS_MS)
                and "limiting update checks" not in str(error).lower()
            ):
                delay = self._STARTUP_RETRY_DELAYS_MS[self._startup_retry_index]
                self._startup_retry_index += 1
                self._startup_timer.start(delay)

        self._check_token = self.runner.submit(run_check, on_done, on_fail)

    def download(self) -> None:
        if self._closed or not self.release or self.phase in ("downloading", "ready", "handing_off"):
            return
        if not (self.service.can_apply() or self.service.mock):
            self.notify("Automatic updates are only available in writable packaged builds.", "info", "Updates")
            return
        release = self.release
        self._set_state("downloading", f"Downloading v{release.version}...")
        self.progress_changed.emit(f"Downloading Wisc v{release.version}...", None, "")

        def on_progress(completed: int, total: int) -> None:
            if total and total > 0:
                pct = max(0, min(1000, int(completed * 1000 / total)))
                mb_done = completed / (1024 * 1024)
                mb_total = total / (1024 * 1024)
                self.progress_changed.emit(
                    f"Downloading Wisc v{release.version}...",
                    pct,
                    f"{mb_done:.1f} / {mb_total:.1f} MB",
                )

        def run_download():
            return self.service.download(release, on_progress)

        def on_done(_path) -> None:
            self._dl_token = None
            self.progress_changed.emit(None, None, "")
            if self._closed:
                return
            self._set_state("ready", f"v{release.version} is ready. Restart when convenient.")
            self.notify(f"Wisc v{release.version} is ready to install.", "success", "Update ready")
            self.ready_to_restart.emit()

        def on_fail(error: Exception) -> None:
            self._dl_token = None
            self.progress_changed.emit(None, None, "")
            if self._closed:
                return
            if isinstance(error, updates.UpdateCancelled):
                self._set_state("available", f"Update available: v{release.version}")
                self.notify("Update download cancelled.", "info", "Updates")
            else:
                self._set_state("available", f"Update download failed: {error}")
                self.notify(str(error), "warning", "Update download failed")

        self._dl_token = self.runner.submit(run_download, on_done, on_fail)

    def cancel_download(self) -> None:
        self.service.cancel.set()

    def later(self) -> None:
        if self.release:
            try:
                self.service.snooze(self.release.version)
            except OSError:
                self.notify("Could not save the update reminder.", "warning", "Updates")

    def apply(self) -> None:
        if self._closed or self.phase != "ready":
            return
        if self.busy():
            self.notify("Wait for Minecraft or mod downloads to finish before restarting.", "warning", "Updates")
            return
        if self.service.mock:
            self.notify("Update preview: packaged builds restart here to apply the update.", "info", "Updates")
            return
        try:
            self.applying = True
            self._set_state("handing_off", "Restarting to apply update...")
            process = self.service.start_helper()
            self._wait_for_helper_ready(process)
        except Exception as error:
            self.applying = False
            self._set_state("ready", f"Could not start updater: {error}")
            self.notify(str(error), "error", "Update failed")

    def _wait_for_helper_ready(self, process, deadline: float | None = None) -> None:
        if self._closed:
            return
        if deadline is None:
            deadline = time.monotonic() + 15.0
        prepared = self.service.prepared
        if prepared is not None and (prepared.parent / "ready.json").is_file():
            self._close_window()
            return
        if process.poll() is not None or time.monotonic() >= deadline:
            result = self.service.result()
            message = result.get("message") or "The updater did not become ready in time."
            self.applying = False
            self._set_state("ready", f"Could not start updater: {message}")
            self.notify(message, "error", "Update failed")
            return
        QTimer.singleShot(50, lambda: self._wait_for_helper_ready(process, deadline))

    def show_dialog(self) -> None:
        if not self.release or self.phase == "handing_off":
            return
        if self._update_window is not None:
            self._update_window.close()
        self._update_window = _UpdateDialog(self, self.release, parent=self._parent_widget())
        self._update_window.show()
        self._update_window.raise_()
        self._update_window.activateWindow()

    def show_release_notes(self) -> None:
        if self.release and self.release.notes:
            version_str = f"v{self.release.version}"
            notes_text = self.release.notes
            page_url = self.release.page_url
        else:
            cache = updates.read_json(self.service.discovery_path)
            doc = cache.get("release") if isinstance(cache, dict) else None
            if isinstance(doc, dict) and doc.get("body"):
                version_str = str(doc.get("name") or doc.get("tag_name") or updates.version_label())
                notes_text = updates.clean_release_notes(str(doc["body"]))
                page_url = str(doc.get("html_url") or f"https://github.com/{updates.REPOSITORY}/releases")
            else:
                version_str = updates.version_label()
                page_url = f"https://github.com/{updates.REPOSITORY}/releases"
                notes_text = (
                    "### What's New in Wisc\n\n"
                    "- **In-Launcher Updater:** Automatic background updates, integrity verification, and one-click restart.\n"
                    "- **Modpacks & Mods:** Browse, download, and install Modrinth & CurseForge content.\n"
                    "- **3D Skin Viewer & Discord Presence:** Live 3D skin preview and Discord Rich Presence.\n"
                    "- **Live Game Logs & Profile Repair:** Stream Minecraft logs in real time and repair installations."
                )
        if self._notes_window is not None:
            self._notes_window.close()
        self._notes_window = _ReleaseNotesDialog(
            version_str,
            notes_text,
            page_url,
            self.accent,
            parent=self._parent_widget(),
        )
        self._notes_window.show()
        self._notes_window.raise_()
        self._notes_window.activateWindow()

    def stop(self) -> None:
        self._closed = True
        self._startup_timer.stop()
        self.service.cancel.set()
        if self._update_window is not None:
            self._update_window.close()
            self._update_window = None
        if self._notes_window is not None:
            self._notes_window.close()
            self._notes_window = None
        if self._check_token is not None:
            self.runner.cancel(self._check_token)
            self._check_token = None
        if self._dl_token is not None:
            self.runner.cancel(self._dl_token)
            self._dl_token = None


class _UpdateBadgeIcon(QWidget):
    """Large centered update/attention icon painted with the active theme accent."""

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
        pen = QPen(QColor(theme.TEXT), 3.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        arrow = QPainterPath()
        arrow.moveTo(cx, cy + 16)
        arrow.lineTo(cx, cy - 16)
        arrow.moveTo(cx - 13, cy - 4)
        arrow.lineTo(cx, cy - 17)
        arrow.lineTo(cx + 13, cy - 4)
        painter.drawPath(arrow)

        tray = QPainterPath()
        tray.moveTo(cx - 18, cy + 12)
        tray.lineTo(cx - 18, cy + 21)
        tray.lineTo(cx + 18, cy + 21)
        tray.lineTo(cx + 18, cy + 12)
        painter.drawPath(tray)


class UpdateReadyPage(QWidget):
    """Full-page prompt shown once an update finishes downloading in the background."""

    back_requested = pyqtSignal()
    restart_requested = pyqtSignal()
    later_requested = pyqtSignal()

    def __init__(self, colors: dict[str, str], parent: QWidget | None = None):
        super().__init__(parent)
        self._colors = colors

        root = QVBoxLayout(self)
        root.setContentsMargins(*theme.PAGE_MARGINS)
        root.setSpacing(theme.PAGE_SPACING)

        root.addStretch(1)

        center_row = QHBoxLayout()
        center_row.addStretch(1)

        card = GlassPanel(radius=theme.RADIUS_PANEL)
        card.setMaximumWidth(560)
        card.setMinimumWidth(460)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(36, 36, 36, 34)
        card_layout.setSpacing(14)

        self._badge = _UpdateBadgeIcon(colors["btn_primary"], card)
        card_layout.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignHCenter)
        card_layout.addSpacing(4)

        self._heading = text_label("A New Update Is Ready", theme.FONT_PAGE_TITLE, bold=True)
        self._heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self._heading)

        self._version_label = text_label("", theme.FONT_BODY, bold=True)
        self._version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self._version_label)

        self._description = text_label(
            "The update has been downloaded and verified in the background. "
            "Restart Wisc to install the new version and continue where you left off. "
            "Your accounts, profiles, and Minecraft files will remain untouched.",
            theme.FONT_BODY,
            muted=True,
        )
        self._description.setWordWrap(True)
        self._description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._description.setFont(QFont("Segoe UI", 10))
        card_layout.addWidget(self._description)

        card_layout.addSpacing(10)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addStretch(1)

        self._later_btn = GlassButton("Later")
        self._later_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        self._later_btn.setMinimumWidth(130)
        self._later_btn.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        self._later_btn.clicked.connect(self.later_requested.emit)
        buttons.addWidget(self._later_btn)

        self._restart_btn = GlassButton("Restart now", accented=True)
        self._restart_btn.setFixedHeight(theme.BUTTON_HEIGHT)
        self._restart_btn.setMinimumWidth(156)
        self._restart_btn.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        bind_button_icon(self._restart_btn, "refresh", size=theme.ICON_BTN)
        self._restart_btn.clicked.connect(self.restart_requested.emit)
        buttons.addWidget(self._restart_btn)

        buttons.addStretch(1)
        card_layout.addLayout(buttons)

        center_row.addWidget(card)
        center_row.addStretch(1)
        root.addLayout(center_row)
        root.addStretch(1)

    def set_release(self, release: updates.Release | None, *, can_apply: bool = True) -> None:
        if release is not None:
            self._heading.setText(f"Wisc v{release.version} Is Ready")
            self._version_label.setText(f"{updates.version_label()}  \u2192  v{release.version}")
        else:
            self._heading.setText("A New Update Is Ready")
            self._version_label.setText(updates.version_label())
        self._restart_btn.setEnabled(can_apply)

    def apply_theme(self, colors: dict[str, str]) -> None:
        self._colors = colors
        self._badge.set_accent(colors["btn_primary"])
