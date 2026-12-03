"""Replay workbench edits while respecting focused cell editors and dialog drafts."""
from PySide6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemDelegate, QAbstractItemView, QAbstractSpinBox, QApplication,
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QMessageBox, QProgressDialog, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QWidget,
)
from shiboken6 import isValid


def _ancestor(widget, kind):
    while widget is not None and not isinstance(widget, kind):
        widget = widget.parentWidget()
    return widget


def _cell_editor(widget):
    table = _ancestor(widget, QTableWidget)
    if table is not None and table.state() == QAbstractItemView.State.EditingState:
        editor = table.indexWidget(table.currentIndex())
        if editor is not None and (widget is editor or editor.isAncestorOf(widget)):
            return table, editor
    return None, None


def _edited_text(table, editor):
    value = table.currentIndex().data(Qt.EditRole)
    return isinstance(editor, QLineEdit) and editor.text() != ('' if value is None else str(value))


def _commit(table, editor):
    table.commitData(editor)
    if isValid(editor) and table.indexWidget(table.currentIndex()) is editor:
        table.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)


def _table_data(table):
    headers = [(item.text(), item.data(Qt.UserRole)) if item is not None else None
               for item in (table.horizontalHeaderItem(c) for c in range(table.columnCount()))]
    rows = []
    for row in range(table.rowCount()):
        cells = []
        for col in range(table.columnCount()):
            item = table.item(row, col)
            cells.append((item.text(), item.flags(), item.data(Qt.UserRole),
                          item.data(Qt.CheckStateRole)) if item is not None else None)
        rows.append(cells)
    return headers, rows


def _value(field):
    if isinstance(field, QTableWidget):
        return _table_data(field)
    if isinstance(field, QListWidget):
        return [field.item(i).data(Qt.CheckStateRole) for i in range(field.count())]
    if isinstance(field, QComboBox):
        items = [(field.itemText(i), field.itemData(i)) for i in range(field.count())]
        return items, field.currentIndex(), field.currentText()
    if isinstance(field, QCheckBox):
        return field.checkState()
    if isinstance(field, QAbstractSpinBox):
        return field.value(), field.lineEdit().text()
    return field.text()


def _restore(field, value):
    if isinstance(field, QTableWidget):
        headers, rows = value
        with QSignalBlocker(field):
            field.setColumnCount(len(headers))
            for col, saved in enumerate(headers):
                if saved is None:
                    field.takeHorizontalHeaderItem(col)
                else:
                    label, key = saved
                    item = QTableWidgetItem(label)
                    item.setData(Qt.UserRole, key)
                    field.setHorizontalHeaderItem(col, item)
            field.setRowCount(len(rows))
            for row, cells in enumerate(rows):
                for col, cell in enumerate(cells):
                    if cell is None:
                        field.takeItem(row, col)
                        continue
                    text, flags, data, checked = cell
                    item = QTableWidgetItem(text)
                    item.setFlags(flags)
                    item.setData(Qt.UserRole, data)
                    item.setData(Qt.CheckStateRole, checked)
                    field.setItem(row, col, item)
    elif isinstance(field, QListWidget):
        with QSignalBlocker(field):
            for i, state in enumerate(value):
                if (item := field.item(i)) is not None:
                    item.setData(Qt.CheckStateRole, state)
    elif isinstance(field, QComboBox):
        items, index, text = value
        if items != [(field.itemText(i), field.itemData(i)) for i in range(field.count())]:
            field.clear()
            for label, data in items:
                field.addItem(label, data)
        field.setCurrentIndex(index)
        if field.isEditable():
            field.setEditText(text)
    elif isinstance(field, QCheckBox):
        field.setCheckState(value)
    elif isinstance(field, QAbstractSpinBox):
        number, text = value
        field.setValue(number)
        field.lineEdit().setText(text)
    else:
        field.setText(value)


def _history_button(parent, forward=False):
    button = QPushButton('→ 重做' if forward else '← 撤回', parent)
    button.setToolTip('重做下一步修改' if forward else '撤回上一步修改（Ctrl+Z）')
    button.setAutoDefault(False)
    # The dispatcher must see the editor and validate it before focus-out commits it.
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setEnabled(False)
    return button


_ACTION_NAMES = {
    'axis.add': '添加坐标轴', 'axis.delete': '清空当前轴定标', 'axis.remove': '删除坐标轴', 'axis.label.edit': '修改轴名',
    'axis.unit.edit': '修改轴单位', 'axis.model.edit': '修改定标模型', 'axis.refit': '重拟合定标',
    'axis.quantitative_y.recover': '按原图刻度恢复数值 Y 轴',
    'axis.confirm': '确认定标', 'axis.recompute': '重新计算', 'axis.tick.add': '添加刻度',
    'axis.tick.edit': '编辑刻度', 'axis.tick.move': '移动刻度', 'axis.tick.delete': '删除刻度',
    'axis.ticks.paste': '粘贴刻度', 'axis.ticks.fill': '填充刻度', 'axis.cells.clear': '清除刻度单元格',
    'axis.tick.reassign': '重新分配刻度', 'axis.shared_source.choose': '选择共享来源',
    'axis.x.reference': '引用 X 刻度', 'axis.manual.takeover': '人工定标',
    'axis.manual.continue': '继续人工定标', 'axis.category.pdf_review': '核对类别刻度',
    'axis.table.row.insert': '插入刻度行', 'axis.table.column.insert': '插入刻度列',
    'calibration.smart': '智能定标', 'calibration.ocr.takeover': '识别空组刻度',
    'calibration.structure.select': '选择子图结构', 'calibration.source.adopt': '采用定标来源',
    'collection.begin': '开始新一组定标', 'crop.bounds.edit': '修改框选范围',
    'point.edit': '编辑数据点', 'point.dialog.edit': '编辑数据点', 'point.cells.paste': '粘贴数据点',
    'point.cells.fill': '填充数据点',
    'point.cells.clear': '清除数据点单元格', 'point.add': '添加数据点', 'point.move': '移动数据点',
    'point.delete': '删除数据点', 'point.error.pick': '取误差端点', 'point.x.round': '修约 X 值',
    'table.decimals': '保留选区小数',
    'point.table.row.insert': '插入数据行', 'point.table.row.move': '移动数据行',
    'point.table.rows.sort': '排列数据行', 'point.table.column.move': '移动数据列',
    'point.table.column.delete': '删除数据列', 'point.table.column.add': '添加数据列',
    'point.table.header.rename': '修改取点表头', 'points.confirm': '确认取点',
    'points.manual.takeover': '人工取点', 'series.axis.rebind': '更改系列坐标轴',
    'panel.label.edit': '修改子图名称', 'panel.manual.add': '添加子图', 'panel.manual.delete': '删除子图',
    'panel.reframe': '原位重框当前子图',
    'panel.ownership.repair': '核对子图归属',
    'target.manual.create': '创建选图', 'target.delete': '删除选图', 'target.identity.edit': '修改图表信息',
    'target.select': '登记选图', 'target.manual.restart': '重新手工建图', 'target.manual.takeover': '手工建图',
    'settings.export.edit': '修改导出设置', 'settings.llm.edit': '修改模型设置',
    'export.headers.edit': '修改导出表头', 'export.series.select': '选择导出系列',
    'analysis.panel.extract': '提取子图数据', 'analysis.panel.calibrate': '子图定标',
    'analysis.panel.model_calibrate': '模型定标', 'analysis.panel.layout': '分析子图结构',
    'analysis.reextract': '重新取点', 'vlm.propose': '模型辅助定位', 'vlm.enhance': '模型复核',
    'semantic.attachment.capture': '保存补充截图', 'semantic.attachment.recognize': '识别补充信息',
    'semantic.legend_units': '识别图例与单位', 'semantic.legend_units.confirm': '确认图例与单位',
    'semantic.apply': '应用图表语义', 'semantic.schema': '识别图表结构',
    'semantic.metadata.apply': '应用图表信息', 'legend.apply': '应用图例',
    'table.cell.edit': '编辑表格', 'table.cells.paste': '粘贴表格', 'table.cells.fill': '填充表格',
    'table.cells.clear': '清除表格单元格',
    'table.review.pairs': '核对表格配对', 'table.reread': '重读表格',
    'table.row.insert': '插入表格行', 'table.row.delete': '删除表格行',
    'table.row.move': '移动表格行', 'table.rows.sort': '排列数据表行',
    'table.column.insert': '插入表格列', 'table.column.delete': '删除表格列',
    'table.column.move': '移动表格列', 'table.grid.delete': '删除整张临时表',
}


def _describe(project, step, forward):
    action = _ACTION_NAMES.get(step.action, step.action)
    context = (step.after_context if forward else None) or step.context
    target_id, panel_id = context.get('target_id'), context.get('panel_id')
    target = next((t for t in project.targets if t.target_id == target_id), None)
    panel = next((p for p in target.panels if p.panel_id == panel_id), None) if target else None
    location = []
    if target_id:
        from app.workbench.caption_registry import display_identity
        location.append(display_identity(target) if target and target.figure_no else target_id)
    if panel_id:
        location.append('子图 ' + ((panel.label if panel else '') or panel_id))
    return ' · '.join([action, *location])


class DialogDraft(QObject):
    """Keep unsubmitted form values in this open dialog only."""

    def __init__(self, dialog, controls):
        super().__init__(dialog)
        self.dialog, self.controls = dialog, controls
        self.fields = []
        self.states = []
        self.cursor = 0
        self.restoring = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.capture)
        self.button = dialog.btn_undo = _history_button(dialog)
        self.redo_button = dialog.btn_redo = _history_button(dialog, forward=True)
        box = dialog.findChild(QDialogButtonBox)
        if box is not None:
            box.addButton(self.button, QDialogButtonBox.ButtonRole.ActionRole)
            box.addButton(self.redo_button, QDialogButtonBox.ButtonRole.ActionRole)
        else:
            bar = QWidget(dialog)
            row = QHBoxLayout(bar)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(self.button)
            row.addWidget(self.redo_button)
            if isinstance(dialog.layout(), QFormLayout):
                dialog.layout().addRow(bar)
            else:
                dialog.layout().addWidget(bar)
        self.button.clicked.connect(lambda: controls.undo(dialog))
        self.redo_button.clicked.connect(lambda: controls.redo(dialog))
        for field in dialog.findChildren(QWidget):
            if field.window() is not dialog:
                continue
            if isinstance(field, QLineEdit) and not _ancestor(
                    field.parentWidget(), (QAbstractSpinBox, QComboBox, QTableWidget)):
                signals = [field.textChanged]
            elif isinstance(field, (QDoubleSpinBox, QSpinBox)):
                signals = [field.valueChanged, field.lineEdit().textChanged]
            elif isinstance(field, QComboBox) and not _ancestor(field.parentWidget(), QTableWidget):
                signals = [field.currentIndexChanged, field.currentTextChanged]
            elif isinstance(field, QCheckBox):
                signals = [field.toggled]
            elif isinstance(field, QListWidget):
                signals = [field.itemChanged]
            elif isinstance(field, QTableWidget):
                model = field.model()
                signals = [field.itemChanged, model.rowsInserted, model.rowsRemoved,
                           model.columnsInserted, model.columnsRemoved]
            else:
                continue
            self.fields.append(field)
            for signal in signals:
                signal.connect(self.schedule)
        self.reset()

    def snapshot(self):
        return ([_value(field) for field in self.fields],
                set(getattr(self.dialog, '_changed_fields', ())))

    def reset(self):
        self.states = [self.snapshot()]
        self.cursor = 0
        self.timer.stop()

    def schedule(self, *_):
        if self.states and not self.restoring:
            # A provider choice and a reference pick can change several fields synchronously.
            self.timer.start(0)

    def capture(self):
        self.timer.stop()
        if self.states and not self.restoring:
            state = self.snapshot()
            if self.states[self.cursor] != state:
                old_fields, _ = self.states[self.cursor]
                if any(isinstance(field, (QLineEdit, QAbstractSpinBox)) and not field.hasAcceptableInput()
                       for field, old, new in zip(self.fields, old_fields, state[0]) if old != new):
                    self.controls.update()
                    return
                del self.states[self.cursor + 1:]
                self.states.append(state)
                self.cursor += 1
            self.controls.update()

    @property
    def can_redo(self):
        return self.cursor + 1 < len(self.states)

    def replay(self, forward):
        self.capture()
        if not (self.can_redo if forward else self.cursor > 0):
            return False
        self.cursor += 1 if forward else -1
        values, touched = self.states[self.cursor]
        self.restoring = True
        try:
            for field, value in zip(self.fields, values):
                if _value(field) != value:
                    _restore(field, value)
            if hasattr(self.dialog, '_changed_fields'):
                self.dialog._changed_fields = set(touched)
            if hasattr(self.dialog, '_redraw'):  # Reference marks follow their draft rows.
                self.dialog._redraw()
        finally:
            self.restoring = False
        self.controls.update()
        return True


class UndoControls(QObject):
    def __init__(self, window, layout):
        super().__init__(window)
        self.window = window
        self.button = _history_button(window)
        self.redo_button = _history_button(window, forward=True)
        layout.addWidget(self.button)
        layout.addWidget(self.redo_button)
        self.button.clicked.connect(lambda: self.undo(window))
        self.redo_button.clicked.connect(lambda: self.redo(window))
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, receiver, event):
        kind = event.type()
        if kind not in (QEvent.Show, QEvent.Hide, QEvent.ShortcutOverride, QEvent.KeyPress):
            return False
        if not isinstance(receiver, QWidget):
            return False
        surface = receiver.window()
        owner = surface
        while owner is not None and owner is not self.window:
            if getattr(owner, 'owns_undo_history', False) or owner.property('skipWorkbenchUndo'):
                return False
            owner = owner.parentWidget()
        if owner is None:
            return False
        if isinstance(surface, (QMessageBox, QFileDialog, QProgressDialog)):
            return False
        if kind == QEvent.Show:
            if receiver is surface and isinstance(surface, QDialog) and surface.layout() is not None:
                draft = getattr(surface, '_undo_draft', None)
                if draft is None:
                    surface._undo_draft = DialogDraft(surface, self)
                else:
                    draft.reset()
                self.update()
            elif isinstance(receiver, QLineEdit) and _ancestor(receiver, QTableWidget):
                receiver.textChanged.connect(self.update)
            return False
        if kind == QEvent.Hide:
            if receiver is surface and (draft := getattr(surface, '_undo_draft', None)):
                draft.timer.stop()
                draft.states.clear()
            elif isinstance(receiver, QLineEdit) and _ancestor(receiver, QTableWidget):
                QTimer.singleShot(0, self, self.update)
            return False
        if (surface is not self.window and not hasattr(surface, '_undo_draft')) or not event.matches(
                QKeySequence.StandardKey.Undo):
            return False
        event.accept()
        if kind == QEvent.KeyPress and not event.isAutoRepeat():
            self.undo(surface)
        return True

    def update(self, *_):
        session = getattr(self.window.project, '_session_undo', None)
        previous = session.top_step if session is not None else None
        following = session.top_redo_step if session is not None else None
        focus = QApplication.focusWidget()
        table, editor = _cell_editor(focus)
        editing = editor is not None and _edited_text(table, editor)
        def update_pair(undo, redo, *, draft=None, editing_here=False):
            draft_undo = bool(draft and draft.cursor > 0)
            draft_redo = bool(draft and draft.can_redo)
            undo.setEnabled(bool(previous) or draft_undo or editing_here)
            redo.setEnabled(draft_redo or (bool(following) and not draft_undo))
            undo_name = ('当前输入' if editing_here else '对话框草稿' if draft_undo else
                         _describe(self.window.project, previous, False) if previous else '没有可撤回的修改')
            redo_name = ('对话框草稿' if draft_redo else
                         _describe(self.window.project, following, True) if redo.isEnabled() else '没有可重做的修改')
            undo.setToolTip(f'撤回（Ctrl+Z） · {undo_name}')
            redo.setToolTip(f'重做 · {redo_name}')

        update_pair(self.button, self.redo_button, editing_here=bool(editing and table.window() is self.window))
        page = getattr(self.window, 'axis_page', None)
        if page is not None and page.is_panel_reframing() and page.isVisible():
            self.button.setEnabled(True)
            self.button.setToolTip('撤回（Ctrl+Z） · 取消本次重框草稿')
            self.redo_button.setEnabled(False)
        for dialog in self.window.findChildren(QDialog):
            draft = getattr(dialog, '_undo_draft', None)
            if draft is not None and dialog.isVisible():
                update_pair(draft.button, draft.redo_button, draft=draft,
                            editing_here=bool(editing and table.window() is dialog))

    def undo(self, surface):
        self._replay(surface, False)

    def redo(self, surface):
        self._replay(surface, True)

    def _replay(self, surface, forward):
        from app.gui.command_log import command
        with command('redo' if forward else 'undo', surface=type(surface).__name__) as report:
            report['outcome'] = self._replay_scope(surface,forward) or 'unavailable'

    def _replay_scope(self,surface,forward):
        page = getattr(self.window, 'axis_page', None)
        if surface is self.window and page is not None and page.isVisible() and page.is_panel_reframing():
            if not forward:
                page._cancel_region_edit()
            return 'panel_reframe_draft'
        session = getattr(self.window.project, '_session_undo', None)
        if session is None:
            return
        draft = getattr(surface, '_undo_draft', None)
        focus = QApplication.focusWidget()
        if focus is not None and focus.window() is surface:
            if isinstance(focus, (QLineEdit, QAbstractSpinBox)) and not focus.hasAcceptableInput():
                self.window.statusBar().showMessage('输入尚未有效提交。请核对输入后重试。', 6000)
                return 'invalid_editor'
            table, editor = _cell_editor(focus)
            if editor is not None:
                edited = _edited_text(table, editor)
                previous = session.top_step
                before_draft = draft.snapshot() if draft else None
                _commit(table, editor)
                if edited and (before_draft == draft.snapshot() if draft else previous is session.top_step):
                    self.window.statusBar().showMessage('单元格修改未提交。请核对输入后重试。', 6000)
                    self.update()
                    return 'uncommitted_cell'
        if draft is not None:
            if draft.replay(forward) or (forward and draft.cursor > 0):
                return 'dialog_draft'
        step = session.top_redo_step if forward else session.top_step
        if step is None:
            return
        description = _describe(self.window.project, step, forward)
        try:
            context = session.redo() if forward else session.undo()
        except (ValueError, OSError) as exc:
            self.window.statusBar().showMessage(str(exc), 8000)
            return 'rejected'
        if context is not None:
            # Forms built from the old target can hold detached objects after restoration.
            self.window._restore_undo_context(context)
            for dialog in self.window.findChildren(QDialog):
                other = getattr(dialog, '_undo_draft', None)
                if other is None or not dialog.isVisible():
                    continue
                reload_form = getattr(dialog, 'reload_after_project_undo', None)
                if reload_form is not None and reload_form(self.window):
                    other.reset()
                else:
                    dialog.reject()
            self.window.statusBar().showMessage(('已重做 · ' if forward else '已撤回 · ') + description, 6000)
        self.update()
        return 'project_step' if context is not None else 'unavailable'
