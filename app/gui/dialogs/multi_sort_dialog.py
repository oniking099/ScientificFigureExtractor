"""Non-modal window that arranges several table columns into ordered sort levels."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QRadioButton, QScrollArea, QVBoxLayout, QWidget)


class MultiSortDialog(QDialog):
    """Each row is one level: a column and its direction. Checked rows apply from top to bottom."""
    apply_requested = Signal(object)

    def __init__(self, parent, columns, excluded=(), current=(), preselect=()):
        """columns: [(key, label)]; excluded: headings that never sort; current: [(key, descending)]."""
        super().__init__(parent)
        self.setWindowTitle('多列排序')
        self.setModal(False)
        self.columns = list(columns)
        self._rows = []
        layout = QVBoxLayout(self)
        note = QLabel('勾选要排序的列，上面的先排；每级可选升序或降序。')
        note.setWordWrap(True)
        layout.addWidget(note)
        if excluded:
            locked = QLabel('不参与排序的列：' + '、'.join(excluded) + '（数值、误差、n 列随整行移动）')
            locked.setWordWrap(True)
            layout.addWidget(locked)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setMaximumHeight(34 * min(len(self.columns), 6) + 12)
        body = QWidget(scroll)
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 0, 0)
        for number in range(len(self.columns)):
            row = QWidget(body)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            check = QCheckBox(f'第{number + 1}级', row)
            combo = QComboBox(row)
            for key, label in self.columns:
                combo.addItem(label, key)
            ascending = QRadioButton('升序', row)
            descending = QRadioButton('降序', row)
            ascending.setChecked(True)
            line.addWidget(check)
            line.addWidget(combo, 1)
            line.addWidget(ascending)
            line.addWidget(descending)
            rows.addWidget(row)
            self._rows.append((check, combo, ascending, descending))
            check.toggled.connect(self._refresh_apply)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton('排序', self)
        self.apply_button.clicked.connect(self.apply)
        close = QPushButton('关闭', self)
        close.clicked.connect(self.close)
        buttons.addWidget(self.apply_button)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.set_levels(current or [(key, False) for key in preselect])

    def offered(self):
        return [label for _, label in self.columns]

    def set_levels(self, levels):
        """Fill the rows top-down with these (key, descending) levels and check them."""
        keys = [key for key, _ in self.columns]
        chosen = [(key, bool(descending)) for key, descending in levels if key in keys]
        spare = iter([key for key in keys if key not in [chosen_key for chosen_key, _ in chosen]])
        for check, combo, ascending, descending in self._rows:
            if chosen:
                key, down = chosen.pop(0)
                combo.setCurrentIndex(keys.index(key))
                (descending if down else ascending).setChecked(True)
                check.setChecked(True)
            else:
                combo.setCurrentIndex(keys.index(next(spare, keys[0])))
                ascending.setChecked(True)
                check.setChecked(False)
        self._refresh_apply()

    def levels(self):
        keys = [key for key, _ in self.columns]
        return [(keys.index(combo.currentData()), descending.isChecked())
                for check, combo, ascending, descending in self._rows if check.isChecked()]

    def _refresh_apply(self, *_):
        self.apply_button.setEnabled(any(check.isChecked() for check, *_ in self._rows))

    def apply(self):
        """Emit the checked levels; a column repeated further down yields to its first level."""
        seen, emitted = set(), []
        for check, combo, ascending, descending in self._rows:
            if not check.isChecked():
                continue
            key = combo.currentData()
            if key in seen:
                check.setChecked(False)
                continue
            seen.add(key)
            emitted.append((key, descending.isChecked()))
        if emitted:
            self.apply_requested.emit(emitted)
