"""Background metadata jobs and explicit review of protected-field suggestions."""
from copy import copy, deepcopy
import threading

from PySide6.QtCore import QObject, Signal, Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout

from app.workbench.history import prepare_candidate, commit_candidate, merge_panel_candidate, transaction
from app.workbench.models import ExtractionTarget
from app.workbench.undo_job import PendingEdit
from app.workbench.legend_unit_semantics import (build_evidence, recognize, apply_results,
                                                 state_digest, measurement_signature)


def _receiver_view(candidate, panel_id):
    # Build evidence from the full figure/page image but only enumerate objects
    # belonging to the receiver. The validation path rejects foreign response IDs.
    view = copy(candidate)
    view.panels = [next(p for p in candidate.panels if p.panel_id == panel_id)]
    view.figure_schema = deepcopy(candidate.figure_schema)
    return view


def _stage_report(candidate, view, panel, report):
    # The recognizer also writes a figure-wide diagnostic. Keep an existing
    # legacy report available, and save this request with its receiver only.
    original = candidate.figure_schema
    old_sources = original.sources if original else {}
    if 'legend_units' in old_sources:
        view.figure_schema.sources['legend_units'] = deepcopy(old_sources['legend_units'])
    else:
        view.figure_schema.sources.pop('legend_units', None)
    candidate.figure_schema = view.figure_schema
    if report.get('panel_id') == panel.panel_id:
        panel.collection['legend_units'] = deepcopy(report)


class LegendUnitsController(QObject):
    finished = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.jobs = {}
        self.finished.connect(self._finished)
        window.points_page.legend_units_requested.connect(self.request)
        window.points_page.legend_units_review_requested.connect(self.review)

    def _message(self, text):
        self.window.statusBar().showMessage(text, 20000)

    def request(self, target, *, automatic=False):
        win = self.window
        if target is None or target.kind != 'chart' or not target.panels or win._document is None:
            if not automatic:self._message('请先打开图表并进入取点页。')
            return
        if not any(t is target for t in win.project.targets):return
        if automatic and win._automatic_stopped(target):
            return
        panel = win._current_panel() if target is win._active_target else None
        if panel is None:
            return
        if automatic and panel.panel_id != getattr(target, '_legend_units_auto_panel_id', panel.panel_id):
            return
        key = (id(win.project), id(target), panel.panel_id)
        if key in self.jobs:
            if not automatic:self._message('当前图的图例与单位正在识别，请稍候。')
            return
        config = deepcopy(win._ctx.config.get('llm') or {})
        if not config.get('enabled') or not config.get('base_url') or not config.get('model'):
            if not automatic:self._message('请在顶部“设置项”中启用并配置模型，再识别图例与单位。')
            return
        operation = (win._begin_automatic_task('识别图例与单位', target, panel) if automatic
                     else win._operation_status.begin('识别图例与单位', target, panel))
        if operation is None:
            return
        candidate = prepare_candidate(win.project, target, config, panel_id=panel.panel_id)
        view = _receiver_view(candidate, panel.panel_id)
        def cancel():
            current = self.jobs.get(key)
            if current is not None and current.get('operation') == operation:
                self.jobs.pop(key, None)
            win._operation_status.finish(operation, '取消', '保留已有图例和单位')
        edit = PendingEdit(win.project, 'semantic.legend_units', cancel=cancel)
        def stop():
            cancel()
            edit.finish()
        win._operation_status.set_cancel(operation, stop)
        candidate._pending_edit = edit
        job = {'key':key,'project':win.project,'target':target,'candidate':candidate,'edit':edit,
               'document':win._document,'scope':getattr(target,'_scope_revision',0),
               'panel_id': panel.panel_id, 'operation': operation}
        self.jobs[key] = job
        source = getattr(win._document, 'path', None) or win._document._pdf_path
        provider = win._engine._ocr_provider
        self._message('正在读取原图、核对图例与单位；可以继续操作，人工修改会使旧响应失效。')

        def worker():
            from app.io.document import Document
            from app.workbench.engine import WorkbenchEngine
            engine = WorkbenchEngine(ocr_provider=provider)
            try:
                engine.document = Document(source)
                bundle = build_evidence(view, document=engine.document, ocr=engine._ocr_page,
                                        source_hash=job['project'].document_hash)
                report = recognize(view, bundle, config, candidate._history_job['cache'])
                report['panel_id'] = panel.panel_id
                _stage_report(candidate, view, view.panels[0], report)
                job['report'] = report
            except Exception as exc:
                job['error'] = f'图例与单位识别未完成：{exc}'
            finally:
                if engine.document is not None:engine.document.close()
            try:self.finished.emit(job)
            except RuntimeError:pass

        try:
            threading.Thread(target=win._operation_status.worker(operation, worker),
                             daemon=True,name='legend-unit-semantics').start()
        except Exception:
            self.jobs.pop(key,None);edit.finish()
            win._operation_status.finish(operation, "未启动")
            raise

    def _finished(self, job):
        if self.jobs.get(job['key']) is not job:
            return
        self.jobs.pop(job['key'],None)
        win=self.window
        try:
            status = self._apply_finished(job)
        except Exception:
            win._operation_status.finish(job['operation'], '失败')
            raise
        win._operation_status.finish(job['operation'], status)

    def _apply_finished(self, job):
        win = self.window
        target = job['target']
        with job['edit'].completing() as live:
            if (not live or win.project is not job['project'] or win._document is not job['document']
                    or not any(t is target for t in win.project.targets)):
                return "未采用"
            if job['scope'] != getattr(target,'_scope_revision',0):
                self._message('识别期间已切换子图或修改操作范围，本次结果未应用；需要时请重新识别。')
                return "未采用"
            if job.get('error'):
                self._message(job['error']+'。请对照原图核对图例与单位。')
                return "失败"
            candidate=job['candidate']
            applied=commit_candidate(win.project,candidate,'semantic.legend_units',
                                     {'target_id':target.target_id,'report':job['report']})
            if applied is None:
                self._message('图例与单位候选未采用，已有数据保留。本次建议记录在当前子图操作历史中。')
                return "未采用"
            win.project.llm_usage.extend(job['report'].get('usage',[]))
        self._refresh(target)
        report=job['report']
        remaining=len(report['unresolved'])+len(report['candidates'])
        self._message(f'图例与单位已核对，应用 {len(report["applied"])} 项；'
                      +(f'还有 {remaining} 项，请对照原图核对。' if remaining else '人工内容已保留。'))
        return "完成"

    def _refresh(self,target):
        win=self.window
        if win.points_page._target is target:win.points_page._reload_table()
        win._refresh_problems()
        win._refresh_ai_status()

    def review(self,target):
        win=self.window
        panel = win._current_panel() if target is win._active_target else None
        if panel is None:
            return
        # A rejected response remains a read-only suggestion in the journal.
        # Only authority rejections for the current measurement can be reviewed.
        from app.workbench.history import undone_event_ids
        history = win.project.operation_history
        excluded = undone_event_ids(history)
        report = panel.collection.get('legend_units')
        for event in reversed(history.get('events', [])):
            detail = event.get('details', {})
            if (event['event_id'] in excluded or event['action'] != 'semantic.legend_units'
                    or detail.get('target_id') != target.target_id or detail.get('panel_id') != panel.panel_id):
                continue
            if detail.get('outcome') == 'discarded_calibration_authority':
                report = detail.get('report') or report
            break
        report = report or (target.figure_schema.sources.get('legend_units') if target.figure_schema else None)
        if not report:
            self._message('当前子图还没有识别结果，请先识别图例与单位。')
            return
        local = report.get('panel_id') == panel.panel_id
        source = _receiver_view(target, panel.panel_id) if local else target
        if measurement_signature(source) != report.get('measurement_signature'):
            self._message('原图或测量已改变，请重新识别后查看建议。')
            return
        bundle={'target_id':target.target_id,'source_hash':report['source_hash'],'evidence':report['evidence'],
                'text_only':report.get('text_only',False)}
        responses=report['responses']
        preview=ExtractionTarget.from_dict(deepcopy(source.to_dict()))
        current=apply_results(preview,bundle,responses['legends'],responses['units'])
        candidates=[row for row in current['candidates'] if row['panel_id'] == panel.panel_id]
        dialog=QDialog(win);dialog.setWindowTitle('图例与单位建议');dialog.resize(640,400)
        layout=QVBoxLayout(dialog)
        hint=QLabel('人工内容默认保留。只勾选您希望采用的候选，再点“应用”；取消不会修改工程。')
        hint.setWordWrap(True);layout.addWidget(hint)
        rows=QListWidget();layout.addWidget(rows)
        for candidate in candidates:
            label='图例' if candidate['field']=='treatment' else '单位'
            oid=candidate['key'].split(':',2)[2]
            if candidate['field']=='unit':
                axis=next(a for a in panel.axis_groups if a.group_id==oid)
                position=f'{axis.role.upper()} {axis.side} · {axis.label} · {oid}'
            else:
                point=next(p for s in panel.series for p in s.points if p.point_id==oid)
                position=f'X={point.x_value}，Y={point.y_value} · {oid}'
            text=f'子图 {panel.label or panel.title} · {position} · {label}：{candidate["old"] or "（空白）"} → {candidate["value"]}'
            item=QListWidgetItem(text);item.setData(Qt.UserRole,candidate['key'])
            item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Unchecked)
            item.setToolTip(candidate['reason']);rows.addItem(item)
        for item in current['unresolved']:
            if isinstance(item, dict) and item.get('panel_id') not in (None, panel.panel_id):
                continue
            reason=item.get('reason','证据不足') if isinstance(item,dict) else str(item)
            rows.addItem('待确认：'+reason+'；请对照原文直接编辑表格。')
        if not rows.count():rows.addItem('没有需要覆盖人工内容的候选。')
        buttons=QDialogButtonBox(QDialogButtonBox.Apply|QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Apply).clicked.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        project=win.project;before=state_digest(target)
        if dialog.exec()!=QDialog.Accepted:return
        selected={rows.item(i).data(Qt.UserRole) for i in range(rows.count())
                  if rows.item(i).checkState()==Qt.Checked and rows.item(i).data(Qt.UserRole)}
        if not selected:return
        if (win.project is not project or win._active_target is not target or win._current_panel() is not panel
                or not any(t is target for t in project.targets) or state_digest(target) != before):
            self._message('当前图或子图已变化，请重新打开建议。')
            return
        candidate = prepare_candidate(project, target, panel_id=panel.panel_id)
        receiver = next(p for p in candidate.panels if p.panel_id == panel.panel_id)
        view = _receiver_view(candidate, panel.panel_id) if local else copy(candidate)
        view.figure_schema = deepcopy(candidate.figure_schema)
        apply_results(view, bundle, responses['legends'], responses['units'], confirmed=selected, only_keys=selected)
        _stage_report(candidate, view, receiver, report)
        from app.workbench.calibration_adoption import invalidate, refresh_human_provenance
        refresh_human_provenance(receiver)
        with transaction(project, 'semantic.legend_units.confirm', 'human',
                         {'target_id': target.target_id, 'panel_id': panel.panel_id}):
            merge_panel_candidate(target, candidate)
            invalidate(project, target)
        self._refresh(target)
        self._message('已应用勾选的建议，可以使用撤回恢复。')
