"""JSON 序列化工具：numpy 标量/数组 → 原生类型（落盘到处都用）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def to_jsonable(obj: Any) -> Any:
    """递归转换 numpy 类型为原生 Python 类型；其余原样返回。"""
    import numpy as np

    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        value = float(obj)
        return value if value == value else None  # NaN → None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return to_jsonable(obj.tolist())
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, float) and obj != obj:
        return None
    return obj


def dump_json(obj: Any, path: Path, *, indent: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(to_jsonable(obj), ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )
