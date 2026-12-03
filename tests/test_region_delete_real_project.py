"""Offline integration check against the saved Longxin He work item and workbook."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from shutil import copy2
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.history import verify_history
from app.workbench.project_store import load_project

# 2026-11-02 起改用固定快照：用户真实使用会持续修改原件（本日 85→25 点），
# 绝对点数/固定点 ID 基准随之失效。快照 = 当日配对保存的工程与 XLSX。
SNAPSHOT = Path(r'D:\project\ACP\测试产物\开发回归\20261102_四项交互优化\基准工程'
                r'\2026-2 Longxin He et al.2025.sfeproj')


def observations(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(book.active.values)
        # Columns F/G of this actual workbook are the measurement and its error.
        return Counter((round(row[5], 10), None if row[6] is None else round(row[6], 10))
                       for row in rows[4:] if isinstance(row[5], (int, float)))
    finally:
        book.close()


def _pick_targets(points):
    """数据驱动选点：距离最近的两个点做框删（矩形内恰含这两点），另取两个
    距框较远的点做连续单击；全程不依赖固定点 ID 或绝对点数。"""
    by_id = list(points.values())
    assert len(by_id) >= 6, '基准工程点数不足以运行删除/撤回链'
    pairs = sorted(combinations(range(len(by_id)), 2),
                   key=lambda ij: abs(by_id[ij[0]]['pixel_x'] - by_id[ij[1]]['pixel_x'])
                   + abs(by_id[ij[0]]['pixel_y'] - by_id[ij[1]]['pixel_y']))
    for i, j in pairs:
        # 与实现一致：框角经视口整数像素（toPoint 舍入）转成场景矩形
        rx = sorted((round(by_id[i]['pixel_x']), round(by_id[j]['pixel_x'])))
        ry = sorted((round(by_id[i]['pixel_y']), round(by_id[j]['pixel_y'])))
        lo_x, hi_x = rx[0], rx[1]
        lo_y, hi_y = ry[0], ry[1]
        hits = [k for k, p in enumerate(by_id)
                if lo_x <= p['pixel_x'] <= hi_x and lo_y <= p['pixel_y'] <= hi_y]
        # 目标两点必须命中；膨胀 2 像素后仍不得裹入第三点（防舍入漂移）
        near = [k for k, p in enumerate(by_id)
                if lo_x - 2 <= p['pixel_x'] <= hi_x + 2 and lo_y - 2 <= p['pixel_y'] <= hi_y + 2]
        if len(hits) == 2 and len(near) == 2 and {i, j} == set(hits):
            outside = [k for k in range(len(by_id)) if k not in (i, j)]
            outside.sort(key=lambda k: -(abs(by_id[k]['pixel_x'] - by_id[i]['pixel_x'])
                                         + abs(by_id[k]['pixel_y'] - by_id[i]['pixel_y'])))
            return [by_id[i], by_id[j], by_id[outside[0]], by_id[outside[1]]]
    pytest.skip('基准工程找不到互不重叠的框选/单击目标点组合')


def test_alternating_undo_restores_real_points_and_saved_pair(tmp_path, monkeypatch):
    source = SNAPSHOT
    if not source.exists():
        pytest.skip('缺少基准工程快照和配对 XLSX')
    path = tmp_path / source.name
    excel = path.with_suffix('.xlsx')
    copy2(source, path)
    copy2(source.with_suffix('.xlsx'), excel)
    original_rows = observations(excel)
    total = sum(original_rows.values())
    app = QApplication.instance() or QApplication([])
    config = SimpleNamespace(get={'llm.enabled': False, 'llm_verify.enabled': False}.get,
                             resolve_path=lambda _: tmp_path / 'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.show()
    try:
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *_: (str(path), ''))
        win.btn_open.click()
        app.processEvents()
        page = win.points_page
        # 工程保存时可能停在定标页（用户真实使用后保存），导航到取点页再验
        if win.stack.currentWidget() is not page:
            win._show_points()
            app.processEvents()
        assert win.stack.currentWidget() is page and page._panel.panel_id == 'pan-ec62095b'
        assert hasattr(win, 'btn_undo'), '取点页缺少工作台撤回入口'
        baseline = deepcopy(page._panel.to_dict()['series'])
        points = {p['point_id']: p for s in baseline for p in s['points']}
        assert len(points) == total and total >= 6
        view = page.image_view
        w, h = view.image_size()
        view.zoom_to(1.0)
        view.centerOn(w / 2, h / 2)
        app.processEvents()

        def pixel(x, y):
            pos = view.mapFromScene(QPointF(x, y))
            if not view.viewport().rect().contains(pos):
                view.centerOn(x, y)     # 远端点滚入视口（场景坐标不受平移影响）
                app.processEvents()
                pos = view.mapFromScene(QPointF(x, y))
                assert view.viewport().rect().contains(pos)
            return pos

        def check_deleted(ids):
            expected = deepcopy(baseline)
            for series in expected:
                series['points'] = [p for p in series['points'] if p['point_id'] not in ids]
            actual = page._panel.to_dict()['series']
            assert [(s['series_id'], s['points']) for s in actual] == [
                (s['series_id'], s['points']) for s in expected]
            assert page.table.rowCount() == total - len(ids)

        drag_a, drag_b, click_a, click_b = _pick_targets(points)
        ids = [p['point_id'] for p in (drag_a, drag_b, click_a, click_b)]
        page.table.setCurrentCell(0, 1)
        page.btn_delete.click()
        check_deleted([])
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(view.viewport(), left, pos=pixel(drag_a['pixel_x'], drag_a['pixel_y']))
        QTest.mouseMove(view.viewport(), pixel(drag_b['pixel_x'], drag_b['pixel_y']))
        QTest.mouseRelease(view.viewport(), left, pos=pixel(drag_b['pixel_x'], drag_b['pixel_y']))
        check_deleted(ids[:2])
        for i, p in enumerate((click_a, click_b), 3):
            QTest.mouseClick(view.viewport(), left,
                             pos=pixel(p['pixel_x'], p['pixel_y']))
            check_deleted(ids[:i])
        win.btn_save.click()
        deleted = load_project(path)
        assert verify_history(deleted)['valid']
        assert deleted.targets[0].panels[0].to_dict()['series'] == page._panel.to_dict()['series']
        removed = Counter((round(points[key]['y_value'], 10), None if points[key]['error'] is None
                           else round(points[key]['error'], 10)) for key in ids)
        assert observations(excel) == original_rows - removed
        saved = [sha256(p.read_bytes()).digest() for p in (path, excel)]
        win.btn_undo.click()
        check_deleted(ids[:3])
        assert page.btn_delete.isChecked()
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        check_deleted(ids[:2])
        win.btn_undo.click()
        check_deleted([])
        assert saved == [sha256(p.read_bytes()).digest() for p in (path, excel)]
        win.btn_save.click()
        win.load_project_file(path)
        assert not win.btn_undo.isEnabled()
        assert win.points_page._panel.to_dict()['series'] == baseline
        assert verify_history(win.project)['valid']
        assert observations(excel) == original_rows
    finally:
        win.hide()
        if win._document is not None:
            win._document.close()
        win.deleteLater()
