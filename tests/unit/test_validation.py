"""Phase 11 校验测试。"""

from __future__ import annotations

from app.axes.axis_model import AxisModel, AxisType, FitError, Tick
from app.models.schemas import DataRecord
from app.tables.table_structure import TableData, TableCell
from app.validation.validator import Validator


def _record(series="A", x=0.0, y=1.0, error=None, conf=0.9, px=None, tx=None):
    return DataRecord(
        source_file="s.pdf", page=1, figure_id="f1", panel_id="", chart_type="line",
        series=series, x_value=x, y_value=y, error=error, confidence=conf,
        raw_value={"px": px if px is not None else x, "py": y},
        extra={"x_theoretical_pixel": tx if tx is not None else (px if px is not None else x)},
    )


def _axis(a=0.01, b=-2.0, ticks=(0, 5, 10), nrmse=0.001):
    model = AxisModel(axis="y", axis_type=AxisType.LINEAR, a=a, b=b)
    model.ticks = [Tick(str(v), str(v), 100.0 + 50 * i, v, "numeric") for i, v in enumerate(ticks)]
    model.fit_error = FitError(r2=1.0, normalized_rmse=nrmse)
    return model


def test_x_duplicate_and_order_flagged():
    records = [
        _record(x=1.0), _record(x=2.0), _record(x=1.0),  # 重复
        _record(x=5.0), _record(x=3.0),                   # 乱序
    ]
    result = Validator().validate(records)
    codes = [i.code for i in result.issues]
    assert "X_DUPLICATE" in codes
    assert "X_ORDER" in codes


def test_y_out_of_axis_range():
    y_axis = _axis(ticks=(0, 5, 10))
    records = [_record(x=1.0, y=2.0), _record(x=2.0, y=40.0)]  # 40 远超 0-10
    result = Validator().validate(records, y_axis=y_axis)
    assert any(i.code == "Y_OUT_OF_AXIS" for i in result.issues)


def test_marker_offset_flagged():
    records = [_record(px=100.0, tx=140.0)]
    result = Validator().validate(records)
    assert any(i.code == "MARKER_OFFSET" for i in result.issues)


def test_errorbar_abnormal():
    records = [_record(y=2.0, error=9.0)]  # error > 2*mean
    result = Validator().validate(records)
    assert any(i.code == "ERRORBAR_ABNORMAL" for i in result.issues)


def test_series_outlier_zscore():
    values = [1.0, 1.1, 0.9, 1.05, 100.0]
    records = [_record(x=float(i), y=v) for i, v in enumerate(values)]
    result = Validator().validate(records)
    assert any(i.code == "SERIES_OUTLIER" for i in result.issues)


def test_mapping_residual_flagged():
    bad = _axis(nrmse=0.09)
    result = Validator().validate([_record()], x_axis=bad, y_axis=bad)
    assert result.n_errors >= 1
    assert any(i.code == "MAPPING_RESIDUAL" for i in result.issues)


def test_table_column_change_flagged():
    cells = [TableCell(row=0, col=c, text="h") for c in range(4)]
    cells += [TableCell(row=1, col=c, text="1") for c in range(4)]
    cells += [TableCell(row=2, col=c, text="2") for c in range(2)]  # 列数突变
    table = TableData(table_id="t1", cells=cells, n_rows=3, n_cols=4)
    result = Validator().validate([], tables=[table])
    assert any(i.code == "TABLE_COLUMN_CHANGE" for i in result.issues)


def test_low_confidence_collected_not_deleted():
    records = [_record(conf=0.9), _record(conf=0.3), _record(conf=0.55)]
    result = Validator().validate(records)
    assert result.low_confidence_indices == [1, 2]
    assert len(records) == 3  # 不删除（第三十六节）


def test_clean_records_no_issues():
    records = [_record(x=float(i), y=1.0 + 0.1 * i) for i in range(5)]
    result = Validator().validate(records, y_axis=_axis())
    assert result.n_errors == 0
    assert result.n_warnings == 0
