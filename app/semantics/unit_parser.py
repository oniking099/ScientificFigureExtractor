"""单位识别：常见科研单位 token（含上标 Unicode ⁻¹ 与 'per' 写法）。"""

from __future__ import annotations

import re

# 单位 token（顺序无关），覆盖浓度/通量/产量/温度/百分比/质量/面积等
UNIT_PATTERN = re.compile(
    r"(?<![A-Za-z])("
    r"µmol\s*m⁻²\s*s⁻¹|μmol\s*m-2\s*s-1|mmol\s*m⁻²\s*s⁻¹|"
    r"nmol\s*cm⁻²\s*s⁻¹|"
    r"ppb|ppm|ppt|"
    r"mg\s*m⁻³|µg\s*m⁻³|μg\s*m⁻³|g\s*m⁻³|"
    r"t\s*/\s*ha|t\s*ha⁻¹|kg\s*ha⁻¹|kg\s*/\s*ha|g\s*/\s*m²|"
    r"°C|°F|"
    r"µmol|μmol|mmol|mol|"
    r"mm|cm|km|m²|ha|"
    r"kPa|MPa|Pa|"
    r"mL|L|"
    r"min|h|d|wk|mo|yr|"
    r"%|‰"
    r")(?![A-Za-z])",
    re.IGNORECASE,
)


def extract_units(text: str) -> list[str]:
    """按出现顺序去重提取单位。"""
    found: list[str] = []
    for match in UNIT_PATTERN.finditer(text or ""):
        unit = match.group(1).strip()
        if unit and unit not in found:
            found.append(unit)
    return found


def normalize_unit(unit: str) -> str:
    """统一常见变体（μ/µ、上标写法）。"""
    replacements = {
        "µ": "μ", "μmol m-2 s-1": "μmol m⁻² s⁻¹", "ug": "μg",
    }
    result = unit
    for old, new in replacements.items():
        result = result.replace(old, new)
    return result
