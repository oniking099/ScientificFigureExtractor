"""The workbench's ordinary crop confirmation on the page-six Table 3."""
import os
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QPushButton

from app.core.config_manager import ConfigManager
from app.gui.pages.document_page import _ask_crop_identity
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.models import ExtractionTarget


def test_table_three_defaults_and_matches_running_card(tmp_path):
    app = QApplication.instance() or QApplication([])
    old_font, old_palette = app.font(), app.palette()
    font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc'
    if font_path.is_file():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        families = QFontDatabase.applicationFontFamilies(font_id)
        assert families
        app.setFont(QFont(families[0], 10))
    palette = QPalette(old_palette)
    for role, color in ((QPalette.Window, '#1c2024'), (QPalette.WindowText, '#f0f3f5'),
                        (QPalette.Base, '#262a30'), (QPalette.Text, '#f0f3f5'),
                        (QPalette.Mid, '#627383'), (QPalette.Highlight, '#387bad'),
                        (QPalette.HighlightedText, '#ffffff')):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    root = Path(__file__).resolve().parents[1]
    paper = root / '测试产物/人工验收/20261124_03_框选确认与默认自动取数/测试副本/2026-10 Laban TL et al.2026.sfeproj'
    config = ConfigManager(root/'config/default.yaml', tmp_path/'user.yaml')
    config.save_user_section('llm.enabled', False)
    config.save_user_section('tasks.work_root', str(tmp_path))
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    win.resize(1200, 810)
    win.move(28, 24)
    win.show()
    with zipfile.ZipFile(paper) as saved:
        document = tmp_path/'Laban.pdf'
        document.write_bytes(saved.read('source.pdf'))
    win.open_document(document)
    page = win.doc_page
    page._goto(6)
    crop = (45, 98, 549, 624)
    opened = []
    errors = []
    def operate():
        dialog = app.activeModalWidget()
        try:
            buttons = {b.text(): b for b in dialog.findChildren(QPushButton) if b.isVisible()}
            assert set(buttons) == {'图', '表', '确认', '取消'}
            assert not dialog.findChildren(QCheckBox) and not dialog.findChildren(QComboBox)
            number, = dialog.findChildren(QLineEdit)
            assert number.text() == '3' and buttons['表'].isChecked()
            assert buttons['图'].mapToGlobal(QPoint()).x() < buttons['表'].mapToGlobal(QPoint()).x()
            assert buttons['图'].height() >= 56 and buttons['图'].width() >= 180
            win.move(win.pos() + QPoint(33, 19))
            QTest.qWait(20)
            opened.append(QRect(dialog.frameGeometry()))
            dialog.grab().save(str(tmp_path/'框选确认窗.png'))
            buttons['图'].click()
            assert buttons['图'].isChecked() and number.text() == ''
            buttons['表'].click()
            assert number.text() == '3'
            number.setText('S1')
            buttons['确认'].click()
        except BaseException as error:
            errors.append(error)
        finally:
            if dialog.isVisible():
                dialog.reject()
    QTimer.singleShot(0, lambda: QTimer.singleShot(0, operate))
    try:
        choice = _ask_crop_identity(page, 6, crop, win._engine.caption_registry)
        if errors:
            raise errors[0]
        assert choice[:2] == ('table', 'S1') and choice[-1] is None
        token = win._operation_status.begin('自动定标', ExtractionTarget(page_no=6, figure_no='Fig. 3'))
        win._operation_status.tasks[token].started_at -= 3
        win.operation_status.refresh()
        app.processEvents()
        card = win.operation_status.overlay
        reference = QRect(card.mapToGlobal(QPoint()), card.size())
        assert card.isVisible() and opened == [reference]
        (tmp_path/'尺寸位置.json').write_text(json.dumps(
            {'crop': opened[0].getRect(), 'foreground_task': reference.getRect()}), encoding='utf-8')
        win._operation_status.finish(token)
    finally:
        win.hide()
        win._document.close()
        win.project._session_undo.close()
        win.deleteLater()
        app.processEvents()
        app.setFont(old_font)
        app.setPalette(old_palette)
