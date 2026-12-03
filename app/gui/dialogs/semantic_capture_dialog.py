"""Review screenshot evidence and explicitly apply scoped semantic fields."""
from __future__ import annotations

import base64
from copy import deepcopy
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from app.gui.widgets.chart_image_view import FittedPixmapLabel
from app.gui.widgets.fill_handle_table import FillHandleTable
from app.workbench.caption_registry import display_identity
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QHeaderView,
    QLabel, QPushButton, QSplitter, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget)

FIELD_LABELS = {
    'figure_no':'图号/表号', 'a1_semantic':'图表名称（Excel A1）', 'caption':'图注/表注',
    'axis_label':'轴名称', 'axis_unit':'原图单位', 'series_name':'系列名称',
    'replication':'重复数 n', 'error_type':'误差类型', 'factor':'处理/分组',
    'table_header':'表格列头（含单位）',
}
STATUS_LABELS = {'captured':'待识别','recognizing':'识别中','recognized':'待校对',
                 'confirmed':'已应用','stale':'数据已变化，请重新识别','failed':'识别未成功'}


class SemanticCaptureDialog(QDialog):
    capture_requested = Signal(str, str)
    recognize_requested = Signal(str)
    apply_requested = Signal(str, object)
    draft_changed = Signal(str, object)

    def __init__(self, target, panel_id='', parent=None):
        super().__init__(parent)
        self.target = target
        self._proposals = []
        self._drafts = {}
        self.setWindowTitle('框选补充信息 — 大模型读取与校对')
        self.resize(1140, 740)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        layout = QVBoxLayout(self)
        identity = display_identity(target)
        title = QLabel(f'当前目标：{identity}　｜　补充图名、图例、单位、处理条件等信息')
        title.setWordWrap(True)
        layout.addWidget(title)
        tools = QHBoxLayout()
        self.role = QComboBox()
        self.role.addItems(['图注/图名','图例','轴名/单位','表名/表头/表注','正文补充说明'])
        self.scope = QComboBox()
        self.scope.addItem('整幅图表（识别后逐项绑定）', '')
        for i,panel in enumerate(target.panels):
            self.scope.addItem(f'子图 {panel.label or i+1} {panel.title}', panel.panel_id)
        index = self.scope.findData(panel_id)
        if index >= 0: self.scope.setCurrentIndex(index)
        self.btn_capture = QPushButton('去原文框选…')
        self.btn_capture.clicked.connect(lambda: self.capture_requested.emit(
            self.role.currentText(), self.scope.currentData() or ''))
        tools.addWidget(QLabel('信息内容：'))
        tools.addWidget(self.role)
        tools.addWidget(QLabel('用于：'))
        tools.addWidget(self.scope,1)
        tools.addWidget(self.btn_capture)
        layout.addLayout(tools)
        row = QHBoxLayout()
        self.attachments = QComboBox()
        self.attachments.currentIndexChanged.connect(self._show_attachment)
        self.btn_recognize = QPushButton('大模型读取截图')
        self.btn_recognize.clicked.connect(lambda: self.recognize_requested.emit(self.attachment_id()))
        row.addWidget(QLabel('已保存截图：'))
        row.addWidget(self.attachments,1)
        row.addWidget(self.btn_recognize)
        self.btn_reset_review = QPushButton('使用最新识别结果')
        self.btn_reset_review.clicked.connect(self._reset_review)
        row.addWidget(self.btn_reset_review)
        layout.addLayout(row)
        self.status = QLabel('先框选信息，再读取截图；识别结果不会自动覆盖已有信息。')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.preview = FittedPixmapLabel('截图将随工程保存')
        self.preview.setMinimumSize(260, 160)
        self.preview.setMaximumHeight(230)
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumHeight(230)
        self.text.setPlaceholderText('大模型读取的原文与需要核对的说明')
        split.addWidget(self.preview)
        split.addWidget(self.text)
        split.setSizes([500,600])
        layout.addWidget(split)
        note = QLabel('勾选要应用的项，可修改“识别结果”和“应用范围”。已有信息不同的项默认不勾选。')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = FillHandleTable(0,6,fill_writer=self._fill_cells)
        self.table.setHorizontalHeaderLabels(['应用','字段/分组名','应用范围','当前信息','识别结果（可修改）','原文依据'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for col,width in enumerate([46,170,190,155,190,180]): self.table.setColumnWidth(col,width)
        self.table.itemChanged.connect(self._edited)
        layout.addWidget(self.table,1)
        footer = QHBoxLayout()
        select_all = QPushButton('全选')
        select_none = QPushButton('全不选')
        select_all.clicked.connect(lambda: self._select_all(True))
        select_none.clicked.connect(lambda: self._select_all(False))
        footer.addWidget(select_all)
        footer.addWidget(select_none)
        footer.addStretch()
        self.btn_apply = QPushButton('应用选中信息')
        self.btn_apply.clicked.connect(lambda: self.apply_requested.emit(
            self.attachment_id(),self.selected_proposals()))
        close = QPushButton('关闭')
        close.clicked.connect(self.reject)
        footer.addWidget(self.btn_apply)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.refresh()

    def attachment_id(self):
        return self.attachments.currentData() or ''

    def current_attachment(self):
        return next((a for a in self.target.semantic_attachments
                     if a.get('id')==self.attachment_id()), None)

    def refresh(self, selected_id='', *, refresh_rows=True):
        selected_id = selected_id or self.attachment_id()
        self.attachments.blockSignals(True)
        self.attachments.clear()
        for i,a in enumerate(self.target.semantic_attachments):
            self.attachments.addItem(f'{i+1}. 第{a.get("page_no", "?")}页 · {a.get("role", "补充信息")} · '
                f'{STATUS_LABELS.get(a.get("status"), "待校对")}',a['id'])
        index=self.attachments.findData(selected_id)
        if index>=0: self.attachments.setCurrentIndex(index)
        elif self.attachments.count(): self.attachments.setCurrentIndex(self.attachments.count()-1)
        self.attachments.blockSignals(False)
        if refresh_rows:self._show_attachment()

    def _binding_options(self, proposal):
        field=proposal['field']
        if field in ('figure_no','a1_semantic','caption'):
            return [('当前图表',{})]
        if field=='table_header':
            return [(f'表头第{c["row"]+1}行第{c["col"]+1}列 · {c["text"]}',
                     {'row_index':str(c['row']),'column_index':str(c['col'])})
                    for c in self.target.table_cells if c['row']<self.target.table_header_rows]
        out=[]
        for i,panel in enumerate(self.target.panels):
            name=f'子图 {panel.label or i+1}'
            if field in ('axis_label','axis_unit'):
                for group in panel.axis_groups:
                    out.append((f'{name} · {group.role.upper()} {group.side} {group.label}',
                                {'panel_id':panel.panel_id,'axis_group_id':group.group_id}))
            elif field in ('series_name','factor','replication','error_type'):
                if field!='series_name':
                    out.append((name,{'panel_id':panel.panel_id}))
                for series in panel.series:
                    out.append((f'{name} · {series.name}',
                                {'panel_id':panel.panel_id,'series_id':series.series_id}))
            else:
                out.append((name,{'panel_id':panel.panel_id}))
        return out

    def _show_attachment(self, *_):
        from app.workbench.semantic_capture import proposal_current_value
        a=self.current_attachment()
        draft=self._drafts.get(self.attachment_id(),(a or {}).get('review_draft'))
        self._proposals=deepcopy([d['proposal'] for d in draft] if draft is not None
                                else (a or {}).get('result',{}).get('proposals',[]))
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._proposals))
        self.preview.clear()
        if a and a.get('image_png_b64'):
            try:
                pix=QPixmap()
                pix.loadFromData(base64.b64decode(a['image_png_b64']))
                self.preview.setPixmap(pix)
            except Exception:
                self.preview.setText('截图无法显示；已保留工程中的原始记录')
        else: self.preview.setText('点击“去原文框选…”添加截图')
        result=(a or {}).get('result') or {}
        self.text.setPlainText(str(result.get('text',''))+'\n\n'+'\n'.join(str(w) for w in result.get('warnings',[])))
        busy=bool(a and a.get('status')=='recognizing')
        self.table.setEnabled(not busy)
        self.btn_recognize.setEnabled(bool(a) and not busy)
        self.btn_reset_review.setEnabled(bool(a and a.get('result')) and not busy)
        self.btn_apply.setEnabled(bool(self._proposals) and not busy and a.get('status')!='stale')
        for row,p in enumerate(self._proposals):
            checkbox=QTableWidgetItem()
            checkbox.setFlags(Qt.ItemFlag.ItemIsEnabled|Qt.ItemFlag.ItemIsUserCheckable)
            current=proposal_current_value(self.target,p)
            checkbox.setCheckState(Qt.CheckState.Checked if not current and p.get('value')
                                   else Qt.CheckState.Unchecked)
            if draft is not None:
                checkbox.setCheckState(Qt.CheckState.Checked if draft[row].get('checked')
                                       else Qt.CheckState.Unchecked)
            self.table.setItem(row,0,checkbox)
            label=QTableWidgetItem(p.get('name','处理/分组') if p['field']=='factor' else FIELD_LABELS.get(p['field'],p['field']))
            if p['field']!='factor': label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row,1,label)
            combo=QComboBox()
            options=self._binding_options(p)
            found=-1
            for i,(text,binding) in enumerate(options):
                combo.addItem(text,binding)
                if all(p.get(k,'')==binding.get(k,'') for k in
                       ('panel_id','axis_group_id','series_id','row_index','column_index')): found=i
            if found>=0: combo.setCurrentIndex(found)
            else:
                combo.insertItem(0,'请选择对应位置',None)
                combo.setCurrentIndex(0)
                checkbox.setCheckState(Qt.CheckState.Unchecked)
            self.table.setCellWidget(row,2,combo)
            for col,value in ((3,current),(4,p.get('value','')),(5,p.get('evidence',''))):
                item=QTableWidgetItem(str(value))
                if col!=4: item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row,col,item)
            combo.currentIndexChanged.connect(lambda _,r=row:self._binding_changed(r))
        self.table.blockSignals(False)
        if a:
            self.status.setText(STATUS_LABELS.get(a.get('status'),'待校对')+
                '。截图和识别记录随工程保存；只应用你勾选的信息。')

    def _row_proposal(self,row):
        p=deepcopy(self._proposals[row])
        p['value']=self.table.item(row,4).text().strip()
        if p['field']=='factor': p['name']=self.table.item(row,1).text().strip()
        binding=self.table.cellWidget(row,2).currentData()
        for key in ('panel_id','axis_group_id','series_id','row_index','column_index'): p.pop(key,None)
        if binding is not None: p.update(binding)
        return p

    def _binding_changed(self,row):
        from app.workbench.semantic_capture import proposal_current_value
        self.table.blockSignals(True)
        self.table.item(row,3).setText(proposal_current_value(self.target,self._row_proposal(row)))
        self.table.item(row,0).setCheckState(Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._save_draft()

    def _edited(self,item):
        if item.column()==1:
            self._binding_changed(item.row())
            return
        if item.column()==4:
            self.table.blockSignals(True)
            self.table.item(item.row(),0).setCheckState(Qt.CheckState.Checked)
            self.table.blockSignals(False)
        if item.column() in (0,4):self._save_draft()

    def _fill_cells(self, changes):
        # Let itemChanged update each row's binding and checkbox, then save the entire draft once.
        from PySide6.QtCore import QSignalBlocker
        with QSignalBlocker(self):
            for row, col, text in changes:
                self.table.item(row, col).setText(text)
        self._save_draft()

    def _select_all(self,checked):
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row,0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._save_draft()

    def _save_draft(self):
        if self.signalsBlocked() or not self.attachment_id():return
        draft=[{'proposal':self._row_proposal(r),
                'checked':self.table.item(r,0).checkState()==Qt.CheckState.Checked}
               for r in range(self.table.rowCount())]
        self._drafts[self.attachment_id()]=deepcopy(draft)
        self.draft_changed.emit(self.attachment_id(),draft)

    def _reset_review(self):
        self._drafts.pop(self.attachment_id(),None)
        self.draft_changed.emit(self.attachment_id(),None)
        self._show_attachment()

    def mark_applied(self):
        self._select_all(False)

    def selected_proposals(self):
        return [self._row_proposal(r) for r in range(self.table.rowCount())
                if self.table.item(r,0).checkState()==Qt.CheckState.Checked]
