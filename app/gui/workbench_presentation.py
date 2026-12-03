"""Position workbench-owned surfaces and style their actions in the active theme."""
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QFontMetricsF, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QStyle, QWidget


def centered_rect(size, center, bounds):
    rect = QRect(bounds.topLeft(), size)
    rect.moveCenter(center)
    rect.moveLeft(max(bounds.left(), min(rect.left(), bounds.right() - rect.width() + 1)))
    rect.moveTop(max(bounds.top(), min(rect.top(), bounds.bottom() - rect.height() + 1)))
    return rect


def center_child(widget):
    parent = widget.parentWidget()
    center = parent.mapFromGlobal(parent.window().frameGeometry().center())
    widget.move(centered_rect(widget.size(), center, parent.rect()).topLeft())


class CenteredNotice(QLabel):
    """A mouse-transparent notice that follows the workbench, including during resize."""

    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet('background: #174568; color: white; border: 2px solid #89c7f3;'
                           'border-radius: 7px; font-weight: bold; padding: 9px 14px;')
        parent.installEventFilter(self)
        self.update_text(text)

    def update_text(self, text):
        self.setText(text)
        self.setMaximumWidth(max(1, self.parentWidget().width() - 24))
        self.setWordWrap(self.fontMetrics().horizontalAdvance(text) + 32 > self.maximumWidth())
        self.adjustSize()
        center_child(self)
        self.raise_()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.Move) and self.isVisible():
            self.update_text(self.text())
        return False


class TitleProjectLabel(QWidget):
    """Project file name in the middle of the caption: still when it fits, else a left-to-right flow."""
    INTERVAL = 30  # ms between frames
    SPEED = 36     # logical px per second
    GAP = 96       # logical px between repeats of an overflowing name

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._text = ''
        self._width = 0.0
        self._offset = 0.0
        self._running = False
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL)
        self._timer.timeout.connect(self._advance)
        self.hide()

    def text(self):
        return self._text

    def setText(self, text):
        text = text or ''
        if text == self._text:
            return
        self._text = text
        self._width = self._measure()
        self._offset = -self._period()
        self.setVisible(bool(text))
        self._sync()

    def set_band(self, x, y, width, height):
        """Occupy the caption between the system title and the status button."""
        self.setGeometry(x, y, max(0, width), max(1, height))
        self._sync()

    def set_active(self, active):
        """Flow only while the workbench itself is shown, restored and active."""
        self._running = bool(active)
        self._sync()

    def flowing(self):
        return self._timer.isActive()

    def _measure(self):
        return QFontMetricsF(self.font()).horizontalAdvance(self._text) if self._text else 0.0

    def _period(self):
        return self._width + self.GAP

    def _sync(self):
        wanted = (self._running and self.isVisible() and self._text
                  and self._width > self.width() > 0)
        if wanted and not self._timer.isActive():
            self._clock.start()
            self._timer.start()
        elif not wanted and self._timer.isActive():
            self._timer.stop()
        self.update()

    def _advance(self):
        period = self._period()
        self._offset = -period + (self._offset + self.SPEED * self._clock.restart() / 1000 + period) % period
        self.update()

    def changeEvent(self, event):
        if event.type() == QEvent.FontChange:
            self._width = self._measure()
            self._sync()
        super().changeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync()

    def paintEvent(self, event):
        if not self._text or self.width() <= 0:
            return
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        line = QRectF(0, 0, self._width, self.height())
        overflow = self._width > self.width()
        x = self._offset if overflow else (self.width() - self._width) / 2
        while True:
            if x + self._width > 0:
                painter.drawText(line.translated(x, 0), Qt.AlignmentFlag.AlignVCenter, self._text)
            if not overflow:
                break
            x += self._period()
            if x >= self.width():
                break
        painter.end()


def button_styles(dark):
    # Foregrounds are paired with fills for every state, including checked + hover.
    if dark:
        panel, inset, fill, hover, line = '#252a31', '#2d3540', '#354b63', '#475f79', '#b0c8df'
        text, active, active_text, focus = '#ffffff', '#a5d6ff', '#102134', '#ffce70'
        disabled, disabled_text, disabled_line = '#292e35', '#adb9c5', '#798b9d'
    else:
        panel, inset, fill, hover, line = '#f7f9fc', '#edf2f8', '#e8f0f8', '#d4e5f5', '#456079'
        text, active, active_text, focus = '#132a40', '#174f7d', '#ffffff', '#a44907'
        disabled, disabled_text, disabled_line = '#eff1f3', '#596673', '#778592'
    return f'''
        QWidget#globalToolbar {{ background: {panel}; border-bottom: 1px solid {line}; }}
        QWidget#historyTools {{ background: {inset}; border-radius: 7px; }}
        QPushButton, QToolButton {{ background-color: {fill}; color: {text};
            border: 1px solid {line}; border-radius: 5px; padding: 3px 7px; }}
        QPushButton:hover, QToolButton:hover {{ background-color: {hover}; }}
        QPushButton:checked, QPushButton:pressed, QToolButton:checked, QToolButton:pressed {{
            background-color: {active}; color: {active_text}; font-weight: bold; }}
        QPushButton:focus, QToolButton:focus {{ border: 2px solid {focus}; }}
        QPushButton:disabled, QToolButton:disabled {{ background-color: {disabled};
            color: {disabled_text}; border: 1px solid {disabled_line}; }}
        QCheckBox {{ color: {text}; }}
        QCheckBox:checked {{ font-weight: bold; }}
        QCheckBox:disabled {{ color: {disabled_text}; }}
        QWidget#globalToolbar QPushButton {{ min-height: 25px; padding: 3px 8px; font-size: 14px; }}
        QPushButton#aiTitleStatus {{ padding: 1px 8px; font-weight: bold; }}
    '''


class WorkbenchPresentation(QObject):
    def __init__(self, window, status_button, fallback_layout):
        super().__init__(window)
        self.window = window
        self.status = status_button
        self.native_title = QApplication.platformName() == 'windows'
        self.platform_window = None
        self.project_label = None
        self._dark = None
        if self.native_title:
            window.setWindowFlag(Qt.ExpandedClientAreaHint)
            window.setWindowFlag(Qt.NoTitleBarBackgroundHint)
            status_button.setParent(window)
            status_button.show()
            self.project_label = TitleProjectLabel(window)
        else:
            fallback_layout.addWidget(status_button)
        status_button.setObjectName('aiTitleStatus')
        status_button.clicked.connect(window._llm_settings)
        self._apply_theme()
        QApplication.instance().installEventFilter(self)

    def _apply_theme(self):
        dark = QApplication.palette().window().color().lightness() < 128
        if self._dark != dark:
            self._dark = dark
            self.window.setStyleSheet(button_styles(dark))
            self.window.flow.refresh_colors(dark)

    def _layout_title(self):
        win = self.window
        handle = win.windowHandle()
        if handle is None:
            return
        height = handle.safeAreaMargins().top() or win.style().pixelMetric(QStyle.PM_TitleBarHeight)
        button_width = height * 1.5
        if self.platform_window:
            native_height, native_width = self.platform_window.caption_metrics()
            height = round(native_height / handle.devicePixelRatio())
            button_width = native_width / handle.devicePixelRatio()
        # The Qt Windows platform draws each caption button 1.5 title-bar heights wide.
        buttons = (Qt.WindowMinimizeButtonHint, Qt.WindowMaximizeButtonHint, Qt.WindowCloseButtonHint)
        reserved = sum(bool(win.windowFlags() & hint) for hint in buttons) * button_width
        width = self.status.sizeHint().width()
        self.status.setGeometry(round(win.width() - reserved) - width - 4, 2, width, max(1, height - 4))
        self.status.raise_()
        if self.project_label is not None:
            self._layout_project_name(height)
        central = win.centralWidget()
        if central is not None:
            layout = central.layout()
            # QMainWindow may already reserve the platform safe area.
            top = max(0, height - central.geometry().top() - central.contentsMargins().top()) + 5
            if layout.contentsMargins().top() != top:
                layout.setContentsMargins(8, top, 8, 5)

    def _layout_project_name(self, height):
        # The system caption uses the application font size: icon, its gap, the title, then a margin.
        title = self.window.windowTitle()
        left = round(8 + 16 + 14 + (self.window.fontMetrics().horizontalAdvance(title) if title else 0) + 24)
        self.project_label.set_band(left, 2, self.status.geometry().left() - 8 - left, max(1, height - 4))

    def show_project_file(self, path):
        """Name of the saved project file in the caption; empty until the project has a file."""
        if self.project_label is not None:
            self.project_label.setText(Path(path).name if path else '')

    def _center_dialog(self, dialog):
        if not dialog.isVisible() or dialog.isMaximized() or dialog.isFullScreen():
            return
        if dialog.property('useTaskCardGeometry'):
            dialog.setGeometry(self.window.operation_status.card_geometry())
            return
        center = self.window.frameGeometry().center()
        screen = QApplication.screenAt(center) or self.window.screen()
        frame = dialog.frameGeometry()
        rect = centered_rect(frame.size(), center, screen.availableGeometry())
        if rect.topLeft() != frame.topLeft():
            dialog.move(dialog.pos() + rect.topLeft() - frame.topLeft())

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.window:
            if kind == QEvent.ApplicationPaletteChange:
                self._apply_theme()
            if kind in (QEvent.Move, QEvent.Resize, QEvent.DevicePixelRatioChange):
                dialog = QApplication.activeModalWidget()
                if (isinstance(dialog, QDialog) and dialog.property('useTaskCardGeometry')
                        and dialog.parentWidget().window() is self.window):
                    QTimer.singleShot(0, dialog, lambda: self._center_dialog(dialog))
            if self.native_title and kind in (QEvent.Show, QEvent.Resize, QEvent.LayoutRequest, QEvent.WindowStateChange,
                                               QEvent.DevicePixelRatioChange, QEvent.SafeAreaMarginsChange):
                if kind == QEvent.Show and self.platform_window is None:
                    from app.gui.windows_workbench import WindowsWorkbench
                    self.platform_window = WindowsWorkbench(int(self.window.winId()))
                    self.window.destroyed.connect(self.platform_window.close)
                    if not self.platform_window.hook:
                        QApplication.setAttribute(Qt.AA_DontUseNativeDialogs)
                self._layout_title()
            if self.project_label is not None and kind in (QEvent.WindowActivate, QEvent.WindowDeactivate,
                                                           QEvent.WindowStateChange):
                self.project_label.set_active(self.window.isActiveWindow() and not self.window.isMinimized())
        elif kind == QEvent.Show and isinstance(watched, QDialog):
            owner = watched.parentWidget()
            while owner is not None and owner is not self.window:
                owner = owner.parentWidget()
            if owner is None:
                return False
            # Qt completes its own default placement and creates the editor's undo
            # buttons during show. A context-bound callback also handles exec().
            QTimer.singleShot(0, watched, lambda: self._center_dialog(watched))
        return False
