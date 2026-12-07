"""Independent live Minecraft process log viewer window for the PyQt6 launcher."""

from __future__ import annotations

from collections import deque
from typing import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget,
)

from wisc.core.credentials import redact_credentials
from wisc.core.paths import ASSETS_DIR
from wisc.ui import theme as theme
from wisc.ui.components import GlassButton, GlassLineEdit, text_label
from wisc.ui.icons import bind_button_icon, refresh_themed_icons
from wisc.ui.skins import StatusDot
from wisc.ui.theme import MUTED, TEXT

MAX_LOG_LINES = 2000
ERROR_TOKENS = ("error", "exception", "fatal", "crash")


def _is_error(line: str) -> bool:
    low = line.lower()
    return any(token in low for token in ERROR_TOKENS)


def _line_color(line: str) -> str:
    low = line.lower()
    if _is_error(line):
        return "#ef5350"
    if "warn" in low:
        return "#ffca28"
    if "info" in low:
        return "#90caf9"
    return "#cfd8dc"


class GameLogsWindow(QWidget):
    """Independent top-level glass log viewer window for live Minecraft output."""

    def __init__(
        self,
        *,
        accent: str = theme.DEFAULT_ACCENT,
        on_notify: Callable[[str, str, str | None], None] | None = None,
        on_export_bundle: Callable[[], None] | None = None,
    ):
        super().__init__(None)
        self._accent = accent
        self._on_notify = on_notify
        self._on_export_bundle = on_export_bundle
        self._buffer: deque[str] = deque(maxlen=MAX_LOG_LINES)
        self._error_blocks: list[int] = []
        self._running = False
        self._auto_scroll = True

        self.setWindowTitle("Wisc — Game Logs")
        self.setWindowIcon(QIcon(str(ASSETS_DIR / "icons" / "wisc.ico")))
        self.resize(860, 540)
        self.setMinimumSize(620, 380)
        self.setWindowFlags(Qt.WindowType.Window)

        panel_layout = QVBoxLayout(self)
        panel_layout.setContentsMargins(16, 14, 16, 14)
        panel_layout.setSpacing(10)

        self._header = QWidget()
        header = QHBoxLayout(self._header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self._status_dot = StatusDot()
        header.addWidget(self._status_dot)
        header.addWidget(text_label("Game Logs", theme.FONT_SECTION_HEADING, bold=True))
        self._status_label = text_label("Idle", theme.FONT_DETAIL, muted=True)
        header.addWidget(self._status_label)
        header.addStretch(1)

        self._auto_btn = GlassButton("Auto-scroll")
        self._auto_btn.setCheckable(True)
        self._auto_btn.setChecked(True)
        self._auto_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(self._auto_btn, "arrow-down-to-line", size=theme.ICON_BTN)
        self._auto_btn.toggled.connect(self._set_auto_scroll)
        header.addWidget(self._auto_btn)

        copy_btn = GlassButton("Copy")
        copy_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(copy_btn, "copy", size=theme.ICON_BTN)
        copy_btn.clicked.connect(self.copy_logs)
        header.addWidget(copy_btn)

        if self._on_export_bundle is not None:
            export_btn = GlassButton("Export Zip")
            export_btn.setToolTip("Export a redacted diagnostic bundle for troubleshooting")
            export_btn.setFixedHeight(theme.COMPACT_HEIGHT)
            bind_button_icon(export_btn, "archive", size=theme.ICON_BTN)
            export_btn.clicked.connect(self._on_export_bundle)
            header.addWidget(export_btn)

        clear_btn = GlassButton("Clear")
        clear_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(clear_btn, "trash", size=theme.ICON_BTN)
        clear_btn.clicked.connect(self.clear_logs)
        header.addWidget(clear_btn)
        panel_layout.addWidget(self._header)

        self._crash_banner = text_label("", theme.FONT_DETAIL)
        self._crash_banner.setWordWrap(True)
        self._crash_banner.setStyleSheet(
            f"background-color: rgba(239, 83, 80, 32);"
            f" color: #ffcdd2;"
            f" border-radius: {theme.scaled_radius(theme.RADIUS_BUTTON):g}px;"
            f" padding: 10px 12px;"
        )
        self._crash_banner.hide()
        panel_layout.addWidget(self._crash_banner)

        filters = QHBoxLayout()
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setSpacing(8)
        self._filter = GlassLineEdit(search_icon=True)
        self._filter.setPlaceholderText("Filter logs...")
        self._filter.setAccessibleName("Filter logs")
        self._filter.setClearButtonEnabled(True)
        self._filter.setFixedHeight(theme.COMPACT_HEIGHT)
        self._filter.textChanged.connect(lambda _text: self._render())
        filters.addWidget(self._filter, 1)
        self._errors_btn = GlassButton("Errors only")
        self._errors_btn.setCheckable(True)
        self._errors_btn.setToolTip("Show error lines only")
        self._errors_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(self._errors_btn, "alert-triangle", size=theme.ICON_BTN)
        self._errors_btn.toggled.connect(lambda _on: self._render())
        filters.addWidget(self._errors_btn)
        self._jump_btn = GlassButton("First error")
        self._jump_btn.setFixedHeight(theme.COMPACT_HEIGHT)
        bind_button_icon(self._jump_btn, "alert-circle", size=theme.ICON_BTN)
        self._jump_btn.clicked.connect(self.jump_to_first_error)
        filters.addWidget(self._jump_btn)
        panel_layout.addLayout(filters)

        self._editor = QPlainTextEdit()
        self._editor.setReadOnly(True)
        self._editor.setMaximumBlockCount(MAX_LOG_LINES)
        self._editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("Consolas", 10)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self._editor.setFont(mono)
        self._editor.setStyleSheet(
            f"QPlainTextEdit {{"
            f" background-color: rgba(10, 12, 18, 175);"
            f" color: {TEXT};"
            f" border: none;"
            f" border-radius: {theme.scaled_radius(theme.RADIUS_BUTTON):g}px;"
            f" padding: 12px;"
            f" selection-background-color: rgba(255, 255, 255, 45);"
            f"}}"
            f" QScrollBar:vertical {{"
            f" background: transparent; width: 8px; margin: 4px 2px 4px 0;"
            f"}}"
            f" QScrollBar::handle:vertical {{"
            f" background: rgba(255, 255, 255, 48); border-radius: 4px; min-height: 28px;"
            f"}}"
            f" QScrollBar::handle:vertical:hover {{"
            f" background: rgba(255, 255, 255, 85);"
            f"}}"
            f" QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,"
            f" QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{"
            f" background: transparent; height: 0px;"
            f"}}"
            f" QScrollBar:horizontal {{"
            f" background: transparent; height: 8px; margin: 0 4px 2px 4px;"
            f"}}"
            f" QScrollBar::handle:horizontal {{"
            f" background: rgba(255, 255, 255, 48); border-radius: 4px; min-width: 28px;"
            f"}}"
            f" QScrollBar::handle:horizontal:hover {{"
            f" background: rgba(255, 255, 255, 85);"
            f"}}"
            f" QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,"
            f" QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{"
            f" background: transparent; width: 0px;"
            f"}}"
        )
        panel_layout.addWidget(self._editor, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        self._count_label = text_label("", theme.FONT_DETAIL, muted=True)
        footer.addWidget(self._count_label)
        footer.addStretch(1)
        panel_layout.addLayout(footer)

        self._apply_styles()
        self._update_count()
        self.set_running(False)

    def _set_auto_scroll(self, enabled: bool) -> None:
        self._auto_scroll = bool(enabled)
        if enabled:
            bar = self._editor.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _apply_styles(self) -> None:
        accent = self._accent or theme.DEFAULT_ACCENT
        self.setStyleSheet(
            f"GameLogsWindow {{"
            f" background-color: #12141a;"
            f"}}"
            f" QPushButton {{"
            f" background-color: rgba(255, 255, 255, 14);"
            f" color: {TEXT};"
            f" border: none;"
            f" border-radius: {theme.scaled_radius(theme.RADIUS_BUTTON):g}px;"
            f" padding: 0 12px;"
            f" font-size: 12px;"
            f"}}"
            f" QPushButton:hover {{"
            f" background-color: rgba(255, 255, 255, 26);"
            f"}}"
            f" QPushButton:pressed {{"
            f" background-color: rgba(255, 255, 255, 36);"
            f"}}"
            f" QPushButton:checked {{"
            f" background-color: {accent};"
            f" color: #ffffff;"
            f"}}"
            f" QPushButton#LogCloseBtn {{"
            f" background-color: transparent;"
            f" padding: 0;"
            f"}}"
            f" QPushButton#LogCloseBtn:hover {{"
            f" background-color: #c42b1c;"
            f" color: #ffffff;"
            f"}}"
            f" QLineEdit {{"
            f" background-color: rgba(255, 255, 255, 12);"
            f" color: {TEXT};"
            f" border: none;"
            f" border-radius: {theme.scaled_radius(theme.RADIUS_BUTTON):g}px;"
            f" padding: 0 10px;"
            f"}}"
            f" QLineEdit:focus {{"
            f" background-color: rgba(255, 255, 255, 18);"
            f"}}"
        )

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        self._apply_styles()
        if self._running:
            self._status_dot.set_color(accent)

    def set_running(self, running: bool) -> None:
        self._running = bool(running)
        self._status_dot.set_color(self._accent if running else MUTED)
        self._status_label.setText("Running" if running else "Idle")
        if running:
            self.clear_crash_summary()

    def set_crash_summary(self, title: str, detail: str) -> None:
        text = f"{title}: {detail}" if title else detail
        if text.strip():
            self._crash_banner.setText(text)
            self._crash_banner.show()

    def clear_crash_summary(self) -> None:
        self._crash_banner.clear()
        self._crash_banner.hide()

    # ── Filtering ───────────────────────────────────────────────────────────

    def _matches(self, line: str) -> bool:
        if self._errors_btn.isChecked() and not _is_error(line):
            return False
        query = self._filter.text().strip().casefold()
        if not query:
            return True
        return query in line.casefold()

    def _insert_line(self, line: str) -> None:
        cursor = self._editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self._editor.toPlainText():
            cursor.insertText("\n")
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(_line_color(line)))
        cursor.insertText(line, fmt)

    def _render(self) -> None:
        self._editor.clear()
        self._error_blocks.clear()
        block = -1
        for line in self._buffer:
            if not self._matches(line):
                continue
            self._insert_line(line)
            block += 1
            if _is_error(line):
                self._error_blocks.append(block)
        self._update_count()
        if self._auto_scroll:
            bar = self._editor.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _update_count(self) -> None:
        errors = sum(1 for line in self._buffer if _is_error(line))
        parts = [f"{len(self._buffer)} lines", f"{errors} error{'s' if errors != 1 else ''}"]
        if self._filter.text().strip() or self._errors_btn.isChecked():
            shown = sum(1 for line in self._buffer if self._matches(line))
            parts.append(f"{shown} shown")
        self._count_label.setText(" \u00b7 ".join(parts))

    def jump_to_first_error(self) -> None:
        if not self._error_blocks:
            if self._on_notify:
                self._on_notify("This log has no error lines.", "info", "Logs")
            return
        block = self._editor.document().findBlockByNumber(self._error_blocks[0])
        if not block.isValid():
            return
        cursor = QTextCursor(block)
        self._editor.setTextCursor(cursor)
        self._editor.centerCursor()

    # ── Content ─────────────────────────────────────────────────────────────

    def append_line(self, line: str, sensitive_values: tuple[str, ...] = ()) -> None:
        cleaned = redact_credentials(str(line).rstrip("\r\n"), sensitive_values)
        if not cleaned:
            return
        self._buffer.append(cleaned)
        bar = self._editor.verticalScrollBar()
        at_bottom = self._auto_scroll or bar.value() >= bar.maximum() - 4
        if self._matches(cleaned):
            self._insert_line(cleaned)
            if _is_error(cleaned):
                self._error_blocks.append(self._editor.document().blockCount() - 1)
            if at_bottom:
                bar.setValue(bar.maximum())
        self._update_count()

    def copy_logs(self) -> None:
        if not self._buffer:
            if self._on_notify:
                self._on_notify("There are no logs to copy yet.", "info", "Logs")
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText("\n".join(self._buffer))
            if self._on_notify:
                self._on_notify("Copied logs to clipboard.", "success", "Logs copied")

    def clear_logs(self) -> None:
        self._buffer.clear()
        self._error_blocks.clear()
        self._editor.clear()
        self.clear_crash_summary()
        self._update_count()
        if self._on_notify:
            self._on_notify("The log view has been cleared.", "info", "Logs cleared")

    def lines(self) -> list[str]:
        return list(self._buffer)


GameLogsDialog = GameLogsWindow
