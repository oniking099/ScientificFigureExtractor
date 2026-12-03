"""人工修正模型（第三十七节）：所有修改记录 original/corrected/reason。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from ..models.schemas import DataRecord
from ..utils.dates import parse_time
from ..workbench.decimal_display import decimal_text, numeric_condition_text


def review_decimal_text(record, field):
    if field == 'x_value':
        source = record.get('x')
        extra = record.get('extra') or {}
        if (extra.get('x_model_type') in ('category', 'datetime')
                or (isinstance(source, str) and source and (source == record.get('category') or parse_time(source)))):
            return None
        return numeric_condition_text(record.get(field), extra.get('x_label') or record.get('x_label') or 'x')
    if field in ('y_value', 'error', 'confidence'):
        return decimal_text(record.get(field))
    return None


@dataclass(frozen=True)
class Correction:
    record_index: int
    field: str
    original_value: Any
    corrected_value: Any
    correction_reason: str
    timestamp: float = field(default_factory=time.time)
    operator: str = "user"

    def to_dict(self) -> dict:
        return {
            "record_index": self.record_index, "field": self.field,
            "original_value": self.original_value, "corrected_value": self.corrected_value,
            "correction_reason": self.correction_reason,
            "timestamp": self.timestamp, "operator": self.operator,
        }


@dataclass
class ReviewSession:
    """一次审核会话：记录集 + 修正历史 + 删除/新增。"""

    records: list[dict] = field(default_factory=list)      # DataRecord dicts
    corrections: list[Correction] = field(default_factory=list)
    deleted_indices: list[int] = field(default_factory=list)
    added_records: list[dict] = field(default_factory=list)
    source_path: Optional[Path] = None
    deleted_columns: list[str] = field(default_factory=list)
    decimal_cells: dict[str, list[str]] = field(default_factory=dict)

    # ------------------------------------------------------------------ 加载/保存

    @classmethod
    def load(cls, final_json: Path) -> "ReviewSession":
        data = json.loads(Path(final_json).read_text(encoding="utf-8"))
        session = cls(records=data.get("records", []), source_path=Path(final_json))
        # 已有修正历史则续接
        corrections_file = final_json.parent / "corrections.json"
        if corrections_file.exists():
            raw = json.loads(corrections_file.read_text(encoding="utf-8"))
            session.corrections = [Correction(**c) for c in raw.get("corrections", [])]
            session.deleted_indices = raw.get("deleted_indices", [])
            session.added_records = raw.get("added_records", [])
            session.decimal_cells = raw.get("decimal_cells") or {}
            for change in session.corrections:
                if 0 <= change.record_index < len(session.records) and not change.field.startswith('__'):
                    session.records[change.record_index][change.field] = change.corrected_value
            session.delete_columns(raw.get('deleted_columns', []))
            session.delete_columns(raw.get("deleted_columns", []))
        return session

    def save(self, directory: Optional[Path] = None) -> Path:
        directory = directory or (self.source_path.parent if self.source_path else Path("."))
        payload = {
            "corrections": [c.to_dict() for c in self.corrections],
            "deleted_indices": sorted(self.deleted_indices),
            "deleted_columns": list(self.deleted_columns),
            "added_records": self.added_records,
            "deleted_columns": self.deleted_columns,
            "records": self.effective_records(),
        }
        if self.decimal_cells:
            payload['decimal_cells'] = self.decimal_cells
        path = directory / "corrections.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    # ------------------------------------------------------------------ 操作

    def edit(self, record_index: int, field: str, new_value, reason: str) -> None:
        record = self.row(record_index)
        old_value = record.get(field)
        if old_value == new_value:
            return
        record[field] = new_value
        self.corrections.append(Correction(
            record_index=record_index, field=field,
            original_value=old_value, corrected_value=new_value,
            correction_reason=reason,
        ))

    def delete(self, record_index: int, reason: str) -> None:
        if record_index not in self.deleted_indices:
            self.deleted_indices.append(record_index)
            self.corrections.append(Correction(
                record_index=record_index, field="__delete__",
                original_value=self.row(record_index).get("y_value"),
                corrected_value=None, correction_reason=reason,
            ))

    def add(self, record: dict, reason: str) -> int:
        self.added_records.append(record)
        self.corrections.append(Correction(
            record_index=-1, field="__add__", original_value=None,
            corrected_value=record.get("y_value"), correction_reason=reason,
        ))
        return len(self.added_records) - 1

    def rename_series(self, old_name: str, new_name: str, reason: str) -> int:
        """批量重命名系列（Series N → 真名）：每个受影响记录独立留痕。"""
        changed = 0
        for index, record in enumerate(self.records):
            if record.get("series") == old_name:
                self.corrections.append(Correction(
                    record_index=index, field="series",
                    original_value=old_name, corrected_value=new_name,
                    correction_reason=reason,
                ))
                record["series"] = new_name
                changed += 1
        for record in self.added_records:
            if record.get("series") == old_name:
                record["series"] = new_name
        return changed

    def series_names(self) -> list[str]:
        """当前记录中出现的系列名（按出现顺序）。"""
        names: list[str] = []
        for i, r in enumerate(self.records):
            if i in self.deleted_indices:
                continue
            name = r.get("series", "")
            if name and name not in names:
                names.append(name)
        return names

    def effective_records(self) -> list[dict]:
        """应用删除与新增后的记录集（原记录顺序保持）。"""
        return [r for i, r in enumerate([*self.records, *self.added_records]) if i not in self.deleted_indices]

    def export_records(self, indices=None):
        """Attach only presentation metadata to a detached record for the paper workbook."""
        if indices is None:
            indices = range(len(self.records) + len(self.added_records))
        rows = []
        for index in indices:
            if index in self.deleted_indices:
                continue
            record = self.row(index)
            fields = [key for key in self.decimal_cells.get(str(index), ())
                      if review_decimal_text(record, key) is not None]
            rows.append(dict(record, _review_decimal_fields=fields) if fields else record)
        return rows

    def row(self, index):
        return self.records[index] if index < len(self.records) else self.added_records[index-len(self.records)]

    def delete_columns(self, fields):
        self.deleted_columns = list(dict.fromkeys([*self.deleted_columns, *fields]))
        for record in [*self.records, *self.added_records]:
            for key in fields:
                record.pop(key, None)

    # ------------------------------------------------------------------ 查询

    def low_confidence_indices(self, threshold: float = 0.6) -> list[int]:
        return [i for i, r in enumerate([*self.records, *self.added_records]) if (r.get("confidence") or 0) < threshold]

    def stats(self) -> dict:
        by_field: dict[str, int] = {}
        for correction in self.corrections:
            by_field[correction.field] = by_field.get(correction.field, 0) + 1
        return {
            "total_corrections": len(self.corrections),
            "deleted": len(self.deleted_indices),
            "added": len(self.added_records),
            "by_field": by_field,
        }
