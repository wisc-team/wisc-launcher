"""Shared centered launcher dialogs with a blurred, dismissible backdrop."""

from PyQt6.QtCore import QEvent, QEventLoop, QEasingCurve, QRect, QSignalBlocker, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QPushButton, QScrollArea, QTextBrowser, QVBoxLayout, QWidget

from wisc.ui import theme
from wisc.ui.components import GlassButton, GlassPanel, enable_smooth_scroll, find_artwork_background, text_label
from wisc.ui.images import blur_image


class LauncherDialog(QDialog):
    """A centered panel with a fixed title/footer and a scrollable body.

    Subclasses keep their cancellation guards by implementing ``reject``.
    Outside clicks are consumed so the underlying page never activates.
    """

    closing = pyqtSignal()

    def __init__(self, title: str, parent: QWidget | None = None, *, width: int = 440):
        window = parent.window() if parent is not None else None
        host = (next((widget for widget in window.findChildren(QWidget)
                      if widget.property("dialogPageHost")), window)
                if window is not None else None)
        super().__init__(host)
        self._host = host
        self._window = window
        self._source = window
        self._panel_width = width
        self._backdrop = QPixmap()
        self._previous_focus = None
        self._fitting = False
        self._reveal = 1.0
        self._closing_result = None
        self._panel_target = QRect()
        self._transition = QVariantAnimation(self)
        self._transition.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._transition.valueChanged.connect(self._animate_frame)
        self._transition.finished.connect(self._animation_finished)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit)
        self._live_backdrop = None
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.WindowType.Widget if host is not None else
                            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setProperty("insetGlassControls", True)
        self.setObjectName("launcherDialog")
        if host is not None:
            host.installEventFilter(self)
            if window is not host:
                window.installEventFilter(self)
            if hasattr(host, "currentChanged"):
                host.currentChanged.connect(self._page_changed)

        self.panel = GlassPanel(self, radius=theme.RADIUS_PANEL)
        self._panel_opacity = QGraphicsOpacityEffect(self.panel)
        self._panel_opacity.setOpacity(1.0)
        self.panel.setGraphicsEffect(self._panel_opacity)
        self.panel.setObjectName("dialogPanel")
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(*theme.DIALOG_MARGINS)
        layout.setSpacing(theme.DIALOG_SPACING)
        self.title_label = text_label(title, theme.FONT_DIALOG_TITLE, bold=True)
        self.title_label.setObjectName("dialogTitle")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        self._header = self.title_label
        self.scroll = QScrollArea()
        self.scroll.setObjectName("contentScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(0)
        self.scroll.viewport().setAutoFillBackground(False)
        enable_smooth_scroll(self.scroll)
        self.content = QWidget()
        self.content.setObjectName("contentScrollBody")
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(theme.DIALOG_SPACING)
        self.scroll.setWidget(self.content)
        layout.addWidget(self.scroll, 1)
        self.content.installEventFilter(self)
        self._footer_widget = QWidget()
        self.footer = QHBoxLayout(self._footer_widget)
        self.footer.setContentsMargins(0, 0, 0, 0)
        self.footer.setSpacing(theme.TOOLBAR_GAP)
        layout.addWidget(self._footer_widget)
        self.panel.installEventFilter(self)
        self.finished.connect(self._release_backdrop)
        runner = getattr(window, "services", None)
        if runner is not None:
            self.enable_live_backdrop(runner)

    def _capture_backdrop(self) -> None:
        if self._host is None or not self._host.isVisible():
            self._backdrop = QPixmap()
            return
        from wisc.ui.live_glass import render_backdrop
        region = QRect(self._host.mapTo(self._source, self._host.rect().topLeft()), self._host.size())
        capture_scale = min(1.0, theme.DIALOG_BACKDROP_LIMIT / max(region.width(), region.height(), 1))
        frame = render_backdrop(self._source, region, capture_scale, self)
        if frame.isNull():
            return
        frame = frame.scaled(theme.DIALOG_BACKDROP_LIMIT, theme.DIALOG_BACKDROP_LIMIT,
                             Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        background = find_artwork_background(self._host)
        appearance = background.appearance if background is not None else theme.DEFAULT_APPEARANCE
        scale = frame.width() / max(1, self._host.width())
        self._backdrop = QPixmap.fromImage(blur_image(frame, max(theme.DIALOG_BLUR_MIN, appearance.blur_radius) * scale))
        self.update()

    def set_title_icon(self, icon: QWidget) -> None:
        """Include a leading mark in the fixed header and its size calculation."""
        self._header = QWidget()
        row = QHBoxLayout(self._header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.DIALOG_SPACING)
        row.addWidget(icon)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.title_label, 1)
        self.panel.layout().insertWidget(0, self._header)

    def add_footer_link(self, text: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("quiet")
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(theme.SEGMENT_HEIGHT)
        self.footer.addWidget(button)
        return button

    def _fit(self) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            if self._host is not None:
                self.setGeometry(self._host.rect())
            else:
                self.setGeometry(self.screen().availableGeometry())
            margin = theme.DIALOG_OUTER_MARGIN
            width = min(self._panel_width, max(1, self.width() - margin * 2))
            self._footer_widget.setVisible(self.footer.count() > 0)
            footer_height = (max(self.footer.sizeHint().height(), self.footer.minimumSize().height())
                             if self.footer.count() else 0)
            self._footer_widget.setFixedHeight(footer_height)
            inner = max(1, width - theme.DIALOG_MARGINS[0] - theme.DIALOG_MARGINS[2])
            for browser in self.content.findChildren(QTextBrowser):
                document = browser.document().clone()
                document.setTextWidth(max(1, inner - 20))
                browser.setFixedHeight(min(max(1, round(document.size().height()) + 8),
                                           max(80, self.height() - 220)))
                document.deleteLater()
            body_height = self.body.heightForWidth(inner) if self.body.hasHeightForWidth() else self.body.sizeHint().height()
            title_height = max(self._header.heightForWidth(inner), self._header.sizeHint().height())
            natural = (body_height + title_height + footer_height + theme.DIALOG_MARGINS[1]
                       + theme.DIALOG_MARGINS[3] + theme.DIALOG_SPACING * (2 if self.footer.count() else 1))
            height = min(max(1, natural), max(1, self.height() - margin * 2))
            self._panel_target = QRect((self.width() - width) // 2, (self.height() - height) // 2, width, height)
            self._animate_frame(self._reveal)
            self.panel.layout().activate()
        finally:
            self._fitting = False

    def enable_live_backdrop(self, runner) -> None:
        if self._host is not None and self._live_backdrop is None:
            from wisc.ui.live_glass import LiveReviewBackdrop
            self._live_backdrop = LiveReviewBackdrop(self, self._source, runner, exclude=self)

    def showEvent(self, event) -> None:
        self._transition.stop()
        self._closing_result = None
        self.panel.setEnabled(True)
        if self._live_backdrop is not None and self._live_backdrop._closed:
            runner = self._live_backdrop._runner
            self._live_backdrop.deleteLater()
            self._live_backdrop = None
            self.enable_live_backdrop(runner)
        if self._host is not None:
            for sibling in self._host.findChildren(LauncherDialog, options=Qt.FindChildOption.FindDirectChildrenOnly):
                if sibling is not self and sibling.isVisible():
                    sibling.reject()
                    sibling._finish_close()
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self._previous_focus = QApplication.focusWidget()
        for browser in self.content.findChildren(QTextBrowser):
            if not browser.property("dialogSizeObserved"):
                browser.document().contentsChanged.connect(lambda: self._fit_timer.start(0))
                browser.setProperty("dialogSizeObserved", True)
        self._fit()
        self._capture_backdrop()
        if self._live_backdrop is not None and self._live_backdrop.sample is None:
            self._live_backdrop._prime()
        super().showEvent(event)
        self._fit_timer.start(0)
        self.raise_()
        self._reveal = 1.0 if self._reduced_motion() else 0.0
        self._animate_frame(self._reveal)
        if self._reveal < 1.0:
            self._start_transition(1.0, theme.DIALOG_OPEN_MS)
        focus = self.focusWidget()
        if focus is not None:
            focus.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.focusNextChild()

    def _reduced_motion(self) -> bool:
        background = find_artwork_background(self._host) if self._host is not None else None
        appearance = background.appearance if background is not None else theme.DEFAULT_APPEARANCE
        return appearance.reduce_motion

    def _animate_frame(self, value) -> None:
        self._reveal = float(value)
        # Blend onto the live page. Only the fully blurred frame covers it.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, self._reveal >= 1.0)
        self._panel_opacity.setOpacity(self._reveal)
        self.panel.setGeometry(self._panel_target.translated(0, round(theme.DIALOG_SLIDE * (1.0 - self._reveal))))
        self.update()

    def _start_transition(self, target: float, duration: int) -> None:
        self._transition.stop()
        # Qt recalculates the current value when changing a stopped animation's duration.
        with QSignalBlocker(self._transition):
            self._transition.setCurrentTime(0)
            self._transition.setDuration(max(1, round(duration * abs(target - self._reveal))))
            self._transition.setStartValue(self._reveal)
            self._transition.setEndValue(target)
        self._transition.start()

    def _animation_finished(self) -> None:
        if self._closing_result is not None:
            self._finish_close()

    def _finish_close(self) -> None:
        if self._closing_result is None:
            return
        result = self._closing_result
        self._transition.stop()
        self._closing_result = None
        super().done(result)

    def done(self, result: int) -> None:
        if self._closing_result is not None:
            return
        self._closing_result = int(result)
        self.panel.setEnabled(False)
        self.closing.emit()
        if not self.isVisible() or self._reduced_motion():
            self._finish_close()
        else:
            self._start_transition(0.0, theme.DIALOG_CLOSE_MS)

    def accept(self) -> None:
        self.done(QDialog.DialogCode.Accepted)

    def reject(self) -> None:
        self.done(QDialog.DialogCode.Rejected)

    def _page_changed(self, _index: int) -> None:
        if self.isVisible():
            self.reject()
            self._finish_close()

    def open(self) -> None:
        if self._host is None:
            super().open()
        else:
            self.show()

    def exec(self) -> int:
        # QDialog.exec makes its owning window modal. Page overlays must keep
        # the launcher's title bar and navigation interactive.
        if self._host is None:
            return super().exec()
        loop = QEventLoop(self)
        self.finished.connect(loop.quit)
        self.setResult(QDialog.DialogCode.Rejected)
        self.show()
        loop.exec()
        try:
            self.finished.disconnect(loop.quit)
            return self.result()
        finally:
            loop.deleteLater()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._window and event.type() == QEvent.Type.Close and self.isVisible():
            self.reject()
            self._finish_close()
        if watched is self._host:
            if event.type() in (QEvent.Type.Move, QEvent.Type.Resize) and self.isVisible():
                self._fit()
                if event.type() == QEvent.Type.Resize:
                    self._capture_backdrop()
            elif event.type() in (QEvent.Type.Close, QEvent.Type.Hide) and self.isVisible():
                self.reject()
                self._finish_close()
        elif watched in (getattr(self, 'content', None), getattr(self, 'panel', None)) and event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            self._fit_timer.start(0)
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
            event.accept()
            return
        super().mousePressEvent(event)

    def _release_backdrop(self, _result: int) -> None:
        self._transition.stop()
        self._fit_timer.stop()
        if self._live_backdrop is not None:
            self._live_backdrop.close()
        self._backdrop = QPixmap()
        if self._previous_focus is not None:
            try:
                self._previous_focus.setFocus(Qt.FocusReason.OtherFocusReason)
            except RuntimeError:
                pass
        self._previous_focus = None

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setOpacity(self._reveal)
            sample = self._live_backdrop.sample if self._live_backdrop is not None else None
            if sample is not None and not sample[1].contains(self.rect()):
                sample = None
            if sample is not None:
                frame, region = sample
                painter.drawImage(region, frame)
            elif not self._backdrop.isNull():
                painter.drawPixmap(self.rect(), self._backdrop)
            else:
                painter.fillRect(self.rect(), QColor(theme.SURFACE))
            painter.setOpacity(1.0)
            tint = QColor(theme.SURFACE)
            tint.setAlpha(round(theme.DIALOG_DIM_ALPHA * self._reveal))
            painter.fillRect(self.rect(), tint)


class MessageDialog(LauncherDialog):
    """Shared information and explicit confirmation prompts."""

    def __init__(self, parent: QWidget | None, title: str, message: str, *, action: str | None = None):
        super().__init__(title, parent, width=460)
        label = text_label(message, theme.FONT_BODY, muted=True)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body.addWidget(label)
        self.footer.addStretch()
        cancel = GlassButton("Cancel" if action else "Close")
        cancel.setFixedHeight(theme.BUTTON_HEIGHT)
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        if action:
            confirm = GlassButton(action, accented=True)
            confirm.setFixedHeight(theme.BUTTON_HEIGHT)
            confirm.setAutoDefault(False)
            confirm.clicked.connect(self.accept)
            self.footer.addWidget(confirm)
        cancel.setFocus()

    @classmethod
    def information(cls, parent: QWidget | None, title: str, message: str) -> None:
        cls(parent, title, message).exec()

    critical = information

    @classmethod
    def confirm(cls, parent: QWidget, title: str, message: str, *, action: str) -> bool:
        return cls(parent, title, message, action=action).exec() == QDialog.DialogCode.Accepted
