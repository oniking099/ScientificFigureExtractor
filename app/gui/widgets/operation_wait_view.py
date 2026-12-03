"""Named waiting cards without a persistent result banner."""

from concurrent.futures import ThreadPoolExecutor, wait
from math import ceil
from time import monotonic

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget
from app.core.task_feedback import current_control, task_feedback
from app.gui.workbench_presentation import centered_rect

WAIT_SECONDS = 2.0


def _label(parent, size, *, bold=False, wrap=True):
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    font = label.font()
    font.setPixelSize(size)
    font.setBold(bold)
    label.setFont(font)
    return label


class OperationWaitView(QFrame):
    """Keep task feedback in the floating card; reserve the workspace for charts."""

    def __init__(self, parent, registry):
        super().__init__(parent)
        self._registry = registry
        self._primary_token = None
        self._latest_terminal = ''
        self._next_refresh = None
        self._native_escape_down = False
        self._draining_keys = False
        self.reframe_owner = None
        self.reframing = False
        self.setObjectName('operationWaitBanner')
        self.setMinimumHeight(100)

        banner = QVBoxLayout(self)
        banner.setContentsMargins(18, 12, 18, 12)
        banner.setSpacing(5)
        heading = QHBoxLayout()
        self.primary_label = _label(self, 30, bold=True)
        self.elapsed_label = _label(self, 17, bold=True, wrap=False)
        heading.addWidget(self.primary_label, 1)
        heading.addWidget(self.elapsed_label, alignment=Qt.AlignmentFlag.AlignRight)
        banner.addLayout(heading)
        self.detail_label = _label(self, 17, bold=True)
        self.phase_label = _label(self, 17)
        self._other_tasks_label = _label(self, 16)
        self._recent_result_label = _label(self, 16)
        for label in (self.detail_label, self.phase_label, self._other_tasks_label, self._recent_result_label):
            banner.addWidget(label)

        self.overlay = QFrame(parent)
        self.overlay.setObjectName('operationWaitCard')
        self.overlay.setStyleSheet("""
            QFrame#operationWaitCard {
                background-color: #132e4b;
                border: 2px solid #699ed0;
                border-radius: 12px;
            }
            QFrame#operationWaitCard QLabel { color: #f5f9ff; }
            QFrame#operationWaitCard QProgressBar {
                border: 1px solid #6886a5;
                border-radius: 4px;
                background-color: #203e5c;
            }
            QFrame#operationWaitCard QProgressBar::chunk {
                border-radius: 3px;
                background-color: #9ad6ff;
            }
            QFrame#operationWaitCard QPushButton {
                background-color: #fff2c8;
                color: #1e2835;
                border: 2px solid #fff2c8;
                border-radius: 6px;
                font-size: 18px;
                font-weight: bold;
                padding: 9px 14px;
            }
            QFrame#operationWaitCard QPushButton:hover { background-color: #ffdc85; }
            QFrame#operationWaitCard QPushButton:focus { border-color: #518dcc; }
            QFrame#operationWaitCard QPushButton:pressed { background-color: #f1c670; }
        """)
        card = QVBoxLayout(self.overlay)
        card.setContentsMargins(25, 21, 25, 23)
        card.setSpacing(10)
        card_heading = QHBoxLayout()
        self._card_title = _label(self.overlay, 34, bold=True)
        self._card_elapsed = _label(self.overlay, 18, bold=True, wrap=False)
        card_heading.addWidget(self._card_title, 1)
        card_heading.addWidget(self._card_elapsed, alignment=Qt.AlignmentFlag.AlignRight)
        card.addLayout(card_heading)
        self._card_origin = _label(self.overlay, 20, bold=True)
        self._card_phase = _label(self.overlay, 20)
        card.addWidget(self._card_origin)
        card.addWidget(self._card_phase)
        self._card_other_tasks = _label(self.overlay, 16)
        card.addWidget(self._card_other_tasks)
        progress = QProgressBar(self.overlay)
        progress.setRange(0, 0)
        progress.setTextVisible(False)
        progress.setFixedHeight(9)
        card.addWidget(progress)
        self._card_hint = _label(self.overlay, 16)
        card.addWidget(self._card_hint)
        self.cancel_button = QPushButton('取消当前任务，恢复手动操作', self.overlay)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_current)
        card_actions = QHBoxLayout()
        self.reframe_button = QPushButton('确认取点范围', self.overlay)
        self.reframe_button.setToolTip('接管当前子图，重新框选范围。')
        self.reframe_button.hide()
        card_actions.addWidget(self.cancel_button)
        card_actions.addWidget(self.reframe_button)
        card_actions.addStretch(1)
        card.addLayout(card_actions)

        # Give the hidden foreground card its normal one-line metrics before the
        # first task runs. Identity confirmation uses this exact layout as its frame.
        self._card_title.setText('正在运行')
        self._card_elapsed.setText('00:00')
        self._card_origin.setText('当前选图')
        self._card_phase.setText('当前阶段')
        self._card_hint.setText('按 Esc 中止当前任务。')
        self._card_other_tasks.hide()
        self._foreground_layout = True
        self._foreground_height = None

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.refresh)
        self.overlay.hide()
        self.hide()
        QApplication.instance().installEventFilter(self)

    def setText(self, text):
        if self._registry.terminal:
            self._latest_terminal = self._registry.terminal
        self.refresh()

    def run_work(self, work, *args, **kwargs):
        """Wait for a data operation, repainting only the workbench's feedback.

        Dispatching a nested Qt event loop here would also deliver asynchronous
        model commits, shortcuts and navigation while the caller owns its state.
        """
        control = current_control()
        def execute():
            if control is None:
                return work(*args, **kwargs)
            with control.active(), task_feedback(None, None):
                return work(*args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(execute)
            while not future.done():
                wait((future,), timeout=.04)
                if not future.done():
                    self.repaint_if_due()
            # A short write can finish between polls. Bind any queued range
            # press to this owner before the caller installs its new state.
            self.repaint_if_due()
            result = future.result()
            if control:
                control.check()
            return result

    def repaint_if_due(self):
        host = self.window()
        navigation = getattr(host, 'panel_reframe', None)
        native = getattr(getattr(host, '_presentation', None), 'platform_window', None)
        if (native is not None and navigation is not None and self.reframe_owner and not self.reframing
                and current_control() is not None
                and native.take_reframe_press(host, (self.reframe_button, host.btn_reframe, host.axis_page.btn_confirm_crop))):
            navigation.request()
        if self._primary_token and self.overlay.isVisible():
            self._poll_escape()
        if self._next_refresh is not None and monotonic() >= self._next_refresh:
            self.refresh()
            if self.overlay.isVisible():
                self.overlay.repaint()

    def refresh(self):
        """Only live operations whose own deadline passed can own the card."""
        tasks = self._registry.tasks
        now = monotonic()
        eligible = {token: task for token, task in tasks.items() if now - task.started_at > WAIT_SECONDS}
        deadlines = [task.started_at + WAIT_SECONDS - now for token, task in tasks.items() if token not in eligible]
        if eligible and not self.reframing:
            self._primary_token = max(eligible, key=lambda t: (eligible[t].synchronous, eligible[t].exclusive))
            self._show_active(eligible[self._primary_token], eligible)
            self._update_elapsed()
            deadlines.append(1.0)
        else:
            self._primary_token = None
            self.overlay.hide()
            self.cancel_button.setEnabled(False)
        if deadlines:
            delay_ms = max(1, ceil(1000 * min(deadlines)))
            self._next_refresh = now + delay_ms / 1000
            self._timer.start(delay_ms)
        else:
            self._timer.stop()
            self._next_refresh = None
            self._latest_terminal = ''
            if self._registry.terminal:
                self._show_terminal(self._registry.terminal)

    def _show_active(self, task, eligible):
        if self._foreground_layout and not task.exclusive:
            self._foreground_height = self.card_geometry().height()
        self._foreground_layout = task.exclusive
        self._banner_colors('#ffedb3', '#ae6509', '#2e200c')
        self.primary_label.setText(f'正在等待 · {task.name}')
        self.detail_label.setText(task.origin)
        self.detail_label.show()
        self.phase_label.setText(f'当前阶段 · {task.phase}')
        self.phase_label.show()
        self.elapsed_label.show()
        other_tasks = [f'{other.name}（{other.origin}）' for token, other in eligible.items()
                       if token != self._primary_token]
        self._other_tasks_label.setText('同时运行 · ' + ' / '.join(other_tasks) if other_tasks else '')
        self._other_tasks_label.setVisible(bool(other_tasks))

        latest = self._latest_terminal.replace('｜', ' · ')
        self._recent_result_label.setText(f'最近结果 · {latest}' if latest else '')
        self._recent_result_label.setVisible(bool(latest))

        cancelable = not task.control.committed
        offer_reframe = bool(self.reframe_owner and task.target_id in ('', self.reframe_owner[0])
                             and task.panel_id in ('', self.reframe_owner[1]))
        self.reframe_button.setVisible(offer_reframe)
        self.cancel_button.setEnabled(cancelable)
        self.cancel_button.setVisible(cancelable and task.exclusive)
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                                  not (task.exclusive or offer_reframe))
        self.overlay.layout().setContentsMargins(*(25, 21, 25, 23) if task.exclusive else (12, 10, 12, 10))
        self.overlay.layout().setSpacing(10 if task.exclusive else 6)
        for label, size in ((self._card_title, 34 if task.exclusive else 20),
                            (self._card_elapsed, 18 if task.exclusive else 14),
                            (self._card_origin, 20 if task.exclusive else 14),
                            (self._card_phase, 20 if task.exclusive else 14)):
            font = label.font()
            font.setPixelSize(size)
            label.setFont(font)
        self._card_title.setText('正在运行 · ' + task.name)
        self._card_origin.setText(task.origin)
        self._card_phase.setText(self.phase_label.text())
        self._card_other_tasks.setText(self._other_tasks_label.text())
        self._card_other_tasks.setVisible(bool(other_tasks))
        if task.synchronous:
            hint = '按 Esc 中止当前任务。' if cancelable else '正在提交结果。'
        elif not task.exclusive:
            hint = '可继续操作，按 Esc 中止此任务。'
        elif not cancelable:
            hint = '请等待当前步骤完成。'
        elif task.name == '智能定标' and '添加刻度' not in task.phase:
            hint = '当前子图的“添加刻度”等手动操作暂不可用。'
        else:
            hint = ''
        if cancelable and task.exclusive and 'Esc' not in hint:
            hint = (hint + ' 按 Esc 中止当前任务。').strip()
        self._card_hint.setText(hint)
        self._card_hint.setVisible(bool(hint))
        self.overlay.show()
        self._position_overlay()

    def _show_terminal(self, text):
        fields = text.split('｜', 3)
        if len(fields) >= 3:
            title, origin, status = fields[:3]
            heading = f'{title} · {status}'
            detail = fields[3] if len(fields) == 4 else ''
        else:
            heading, origin, status, detail = text, '', text, ''
        if any(word in status for word in ('失败', '未启动')):
            self._banner_colors('#ffe3df', '#a9271c', '#681710')
        elif '完成' in status or '已采用' in status:
            self._banner_colors('#e1f5e9', '#358153', '#153f29')
        else:
            self._banner_colors('#edf2f8', '#597b9d', '#203a56')
        self.primary_label.setText(heading)
        self.detail_label.setText(origin)
        self.detail_label.setVisible(bool(origin))
        self.phase_label.setText(detail)
        self.phase_label.setVisible(bool(detail))
        self.elapsed_label.hide()
        self._other_tasks_label.hide()
        self._recent_result_label.hide()

    def _banner_colors(self, background, border, foreground):
        style = f"""
            QFrame#operationWaitBanner {{
                background-color: {background};
                border: 1px solid {border};
                border-left: 6px solid {border};
                border-radius: 6px;
            }}
            QFrame#operationWaitBanner QLabel {{ color: {foreground}; }}
        """
        if self.styleSheet() != style:
            self.setStyleSheet(style)

    def _cancel_current(self):
        if self._primary_token is not None:
            self._registry.cancel(self._primary_token)

    def _poll_escape(self):
        # Do not run a nested Qt event loop while the caller owns a save/open
        # transaction. Only deliver posted key presses and the native Esc key.
        self._draining_keys = True
        try:
            QCoreApplication.sendPostedEvents(None, QEvent.Type.KeyPress)
        finally:
            self._draining_keys = False
        import sys
        if sys.platform != 'win32' or self._primary_token is None:
            return
        import ctypes
        from ctypes import wintypes
        api = ctypes.windll.user32
        api.GetForegroundWindow.restype = wintypes.HWND
        api.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT, wintypes.UINT]
        hwnd = int(self.window().winId())
        if api.GetForegroundWindow() != hwnd:
            self._native_escape_down = False
            return
        message = wintypes.MSG()
        pressed = bool(api.GetAsyncKeyState(0x1B) & 0x8000)
        cancel = pressed and not self._native_escape_down
        self._native_escape_down = pressed
        # Discard workbench keystrokes while a synchronous transaction owns the
        # UI. A queued unrelated key must not conceal a subsequent short Esc tap.
        for _ in range(64):
            if not api.PeekMessageW(ctypes.byref(message), hwnd, 0x0100, 0x0100, 1):
                break
            if message.wParam == 0x1B and not (message.lParam & (1 << 30)):
                cancel = True
        if cancel:
            self._cancel_current()

    def _update_elapsed(self):
        task = self._registry.tasks.get(self._primary_token)
        if task is not None:
            minutes, seconds = divmod(max(0, int(monotonic() - task.started_at)), 60)
            text = f'已等待 {minutes:02d}:{seconds:02d}'
            self.elapsed_label.setText(text)
            self._card_elapsed.setText(text)

    def card_geometry(self, *, exclusive=True):
        """Screen rectangle used by the foreground card, including on secondary monitors."""
        parent = self.parentWidget()
        width = min(760 if exclusive else 460, max(1, parent.width() - 32))
        if exclusive and not self._foreground_layout:
            height = self._foreground_height
        else:
            self.overlay.ensurePolished()
            layout = self.overlay.layout()
            layout.activate()
            height = max(self.overlay.minimumSizeHint().height(), layout.totalHeightForWidth(width))
        bounds = QRect(parent.mapToGlobal(parent.rect().topLeft()), parent.size())
        return centered_rect(QSize(width, height), parent.window().frameGeometry().center(), bounds)

    def _position_overlay(self):
        rect = self.card_geometry(exclusive=self._foreground_layout)
        self.overlay.setGeometry(QRect(self.parentWidget().mapFromGlobal(rect.topLeft()), rect.size()))
        self.overlay.raise_()

    def eventFilter(self, watched, event):
        if not hasattr(self, '_draining_keys'):
            return False
        if (self._draining_keys and event.type() == QEvent.Type.KeyPress and isinstance(watched, QWidget)
                and watched.window() is self.window() and watched.isEnabled() and event.key() != Qt.Key.Key_Escape):
            event.accept()
            return True
        if (self._primary_token is not None and self.overlay.isVisible()
                and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and isinstance(watched, QWidget) and watched.window() is self.window()
                and event.key() == Qt.Key.Key_Escape):
            event.accept()
            if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
                self._cancel_current()
            return True
        if (watched is self.parentWidget() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show)
                and not self.overlay.isHidden()):
            self._position_overlay()
        return super().eventFilter(watched, event)
