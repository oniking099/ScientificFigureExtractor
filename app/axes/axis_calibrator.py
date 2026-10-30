"""坐标标定（第十五节）：刻度 (pixel, value) → 数学模型，禁止"看起来均匀"式判断。

- ≥3 可靠刻度：比较 Linear/Log10/Ln/DateTime/Category，按拟合残差择优
- 2 刻度：仅两点可解模型（linear/datetime），confidence ≤ 0.7
- 残差分段结构 → broken axis 检测（分段拟合）
- 全部指标：R²、RMSE、normalized RMSE、单调性
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from .axis_model import AxisModel, AxisType, FitError, Tick

# normalized RMSE（相对值域）低于该值视为优秀拟合
GOOD_FIT_NRMSE = 0.02
# 2 刻度模型的置信度上限（第十五节）
TWO_TICK_CONF_CAP = 0.7


class AxisCalibrator:
    def fit(self, axis: str, ticks: list[Tick], *,
            robust_geometry: bool = False) -> AxisModel:
        # 只丢弃"数值语义但值缺失"的废刻度；category 的 NaN 由类别分支赋索引
        ticks = [t for t in ticks if not (t.kind == "numeric" and np.isnan(t.value))]
        if not ticks:
            model = AxisModel(axis=axis)
            model.confidence = 0.0
            return model
        ticks = sorted(ticks, key=lambda t: t.pixel)
        model = AxisModel(axis=axis, ticks=ticks)

        kinds = {t.kind for t in ticks}
        n = len(ticks)
        pixels = np.array([t.pixel for t in ticks], dtype=float)
        values = np.array([t.value for t in ticks], dtype=float)

        numeric_like = {"numeric", "pow10", "month", "quarter", "ordinal"}  # 值本身即数值语义
        time_kinds = {"full-date", "year"}
        if kinds & time_kinds and np.all(values > 10 ** 8):
            # 完整日期/年份刻度（timestamp 量级）→ datetime 直线拟合优先
            candidate = self._fit_transform(model, pixels, values, "timestamp", AxisType.DATETIME)
            if candidate is not None and candidate.fit_error.normalized_rmse <= GOOD_FIT_NRMSE:
                candidate.confidence = self._confidence(candidate, n)
                return candidate

        # 连读归一后的 10^n 已有对数语义；两刻度也必须保留 log10 换算。
        if not (kinds - numeric_like) and sum(t.kind == "pow10" for t in ticks) >= 2:
            candidate = self._fit_transform(model, pixels, values, "log10", AxisType.LOG10)
            if candidate is not None:
                candidate.confidence = self._confidence(candidate, n)
                if n == 2:
                    candidate.confidence = min(candidate.confidence, TWO_TICK_CONF_CAP)
                return candidate

        if kinds - numeric_like:
            # 其余非数值语义（category/纯文本）→ 类别轴
            return self._fit_category(model, ticks)

        if n < 2:
            model.confidence = 0.1
            return model
        if n == 2:
            return self._fit_two_ticks(model, pixels, values, kinds)

        # n ≥ 3：比较候选模型
        candidates: list[AxisModel] = []
        linear = self._fit_transform(model, pixels, values, "linear", AxisType.LINEAR)
        if linear:
            candidates.append(linear)
        if np.all(values > 0) and np.ptp(np.log10(values)) >= 0.4:
            log10 = self._fit_transform(model, pixels, values, "log10", AxisType.LOG10)
            if log10:
                candidates.append(log10)
            ln = self._fit_transform(model, pixels, values, "ln", AxisType.LN)
            if ln:
                candidates.append(ln)
        datetime_fit = self._fit_transform(model, pixels, values, "timestamp", AxisType.DATETIME)
        if datetime_fit and kinds & time_kinds:
            candidates.append(datetime_fit)

        candidates = [c for c in candidates if c.fit_error.monotonic]
        if not candidates:
            candidates = [linear] if linear else []

        if not candidates:
            model.confidence = 0.05
            return model

        best = min(candidates, key=lambda c: c.fit_error.normalized_rmse)
        # 分差不显著（Δ nRMSE < 0.005）→ 选更简单的模型（linear 优先）
        for simpler in (linear,):
            if simpler is not None and simpler is not best and \
               simpler.fit_error.normalized_rmse <= best.fit_error.normalized_rmse + 0.005:
                best = simpler

        # broken axis 检测：整体拟合残差大但分段极好
        if best.axis_type == AxisType.LINEAR and best.fit_error.normalized_rmse > 0.01 and n >= 5:
            broken = self._try_broken(model, pixels, values)
            if broken is not None:
                return broken

        # Auto OCR often centers the first/last label a few pixels away from
        # the actual tick mark. For an otherwise regular numeric axis, a
        # median-slope fit prevents those edge boxes from biasing all values.
        # Manual refits retain ordinary least squares (the default above).
        if robust_geometry and best.axis_type == AxisType.LINEAR:
            robust = self._fit_regular_robust(model, pixels, values)
            if robust is not None:
                best = robust

        best.confidence = self._confidence(best, n)
        return best

    # ------------------------------------------------------------------ 拟合

    @staticmethod
    def _least_squares(pixels: np.ndarray, values: np.ndarray) -> tuple[float, float, FitError]:
        a, b = np.polyfit(pixels, values, 1)
        predicted = a * pixels + b
        residuals = values - predicted
        ss_res = float(np.sum(residuals ** 2))
        ss_tot = float(np.sum((values - values.mean()) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else (1.0 if ss_res < 1e-12 else 0.0)
        rmse = float(np.sqrt(np.mean(residuals ** 2)))
        value_range = float(np.ptp(values)) if np.ptp(values) > 0 else 1.0
        diffs = np.diff(values)
        monotonic = bool(np.all(diffs > 0) or np.all(diffs < 0))
        return float(a), float(b), FitError(r2=r2, rmse=rmse, normalized_rmse=rmse / value_range, monotonic=monotonic)

    @staticmethod
    def _fit_regular_robust(base: AxisModel, pixels: np.ndarray,
                            values: np.ndarray) -> Optional[AxisModel]:
        if len(pixels) < 5:
            return None
        pixel_gaps = np.diff(pixels)
        value_steps = np.diff(values)
        median_gap = float(np.median(pixel_gaps))
        median_step = float(np.median(value_steps))
        if median_gap <= 0 or abs(median_step) < 1e-12:
            return None
        # Both guards are dimensionless; irregular/broken axes keep the
        # ordinary or segmented fit selected above.
        if (float(np.ptp(pixel_gaps)) > 0.08 * median_gap
                or float(np.max(np.abs(value_steps - median_step)))
                > 0.001 * abs(median_step)):
            return None
        slopes = [(values[j] - values[i]) / (pixels[j] - pixels[i])
                  for i in range(len(pixels)) for j in range(i + 1, len(pixels))]
        a = float(np.median(slopes))
        b = float(np.median(values - a * pixels))
        residuals = values - (a * pixels + b)
        ss_res = float(np.sum(residuals ** 2))
        ss_tot = float(np.sum((values - values.mean()) ** 2))
        rmse = float(np.sqrt(np.mean(residuals ** 2)))
        err = FitError(
            r2=1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0,
            rmse=rmse,
            normalized_rmse=rmse / float(np.ptp(values)),
            monotonic=bool(np.all(value_steps > 0) or np.all(value_steps < 0)),
        )
        return AxisModel(axis=base.axis, axis_type=AxisType.LINEAR,
                         transform="linear", a=a, b=b, ticks=base.ticks,
                         fit_error=err)

    def _fit_transform(self, base: AxisModel, pixels, values, transform: str, axis_type: str) -> Optional[AxisModel]:
        if transform == "log10":
            if np.any(values <= 0):
                return None
            fitted = np.log10(values)
        elif transform in ("ln", "exponential"):
            if np.any(values <= 0):
                return None
            fitted = np.log(values)
        elif transform == "timestamp":
            if np.any(values < 10 ** 8):  # 不是 timestamp 量级（1990s ≈ 6-9×10^8）
                return None
            fitted = values
        else:
            fitted = values
        a, b, err = self._least_squares(pixels, fitted)
        model = AxisModel(
            axis=base.axis, axis_type=axis_type, transform=transform, a=a, b=b,
            ticks=base.ticks, fit_error=err,
        )
        return model

    def _fit_two_ticks(self, model, pixels, values, kinds) -> AxisModel:
        """两点：只能解 linear（或 datetime-linear），confidence 封顶 0.7。"""
        a = (values[1] - values[0]) / (pixels[1] - pixels[0]) if pixels[1] != pixels[0] else 0.0
        b = values[0] - a * pixels[0]
        axis_type = AxisType.DATETIME if kinds & {"full-date", "year"} and np.all(values > 10 ** 9) else AxisType.LINEAR
        transform = "timestamp" if axis_type == AxisType.DATETIME else "linear"
        fitted = AxisModel(
            axis=model.axis, axis_type=axis_type, transform=transform, a=float(a), b=float(b),
            ticks=model.ticks,
            fit_error=FitError(r2=1.0, rmse=0.0, normalized_rmse=0.0, monotonic=True),
        )
        fitted.confidence = TWO_TICK_CONF_CAP
        return fitted

    def _fit_category(self, model, ticks: list[Tick]) -> AxisModel:
        """类别轴：按像素顺序建索引，检查像素间距一致性，index = a·pixel + b。"""
        pixels = np.array([t.pixel for t in ticks], dtype=float)
        indices = np.arange(len(ticks), dtype=float)
        a, b, err = self._least_squares(pixels, indices)
        # 类别刻度值改为索引（Tick 是 frozen 的，重建）
        model.ticks = [
            Tick(raw_text=t.raw_text, text=t.text, pixel=t.pixel, value=float(index),
                 kind=t.kind, confidence=t.confidence, bbox=t.bbox)
            for index, t in enumerate(ticks)
        ]
        model.axis_type = AxisType.CATEGORY
        model.transform = "index"
        model.a, model.b, model.fit_error = a, b, err
        # 间距一致性：好 → 高置信；间距乱 → 类别顺序可疑
        gaps = np.diff(sorted(pixels))
        consistent = len(gaps) < 2 or float(np.ptp(gaps)) <= 0.6 * float(np.median(gaps) + 1e-9)
        model.confidence = (0.85 if consistent else 0.5) * (min(1.0, len(ticks) / 4))
        return model

    def _try_broken(self, model, pixels, values) -> Optional[AxisModel]:
        """broken axis：找断点使两段拟合都极好。"""
        # A break may skip a value interval, but cannot reverse direction.
        # Conflicting labels must remain visible for review, not be made into
        # two perfect fits with a fabricated monotonic=True result.
        differences = np.diff(values)
        if not (np.all(differences > 0) or np.all(differences < 0)):
            return None
        n = len(pixels)
        best_split, best_err = None, None
        for split in range(2, n - 2):
            left_pixels, left_values = pixels[:split], values[:split]
            right_pixels, right_values = pixels[split:], values[split:]
            _, _, err_l = self._least_squares(left_pixels, left_values)
            _, _, err_r = self._least_squares(right_pixels, right_values)
            combined = err_l.normalized_rmse + err_r.normalized_rmse
            if best_err is None or combined < best_err:
                best_err, best_split = combined, split
        if best_split is None or best_err is None:
            return None
        if best_err > 2 * GOOD_FIT_NRMSE:
            return None
        lp, lv = pixels[:best_split], values[:best_split]
        rp, rv = pixels[best_split:], values[best_split:]
        la, lb, _ = self._least_squares(lp, lv)
        ra, rb, _ = self._least_squares(rp, rv)
        segments = [
            (float(lp[0]), float(lp[-1]), float(la), float(lb)),
            (float(rp[0]), float(rp[-1]), float(ra), float(rb)),
        ]
        model.axis_type = AxisType.LINEAR
        model.transform = "linear"
        model.broken = True
        model.segments = segments
        model.fit_error = FitError(r2=1.0, rmse=0.0, normalized_rmse=best_err / 2, monotonic=True)
        model.confidence = 0.75
        return model

    @staticmethod
    def _confidence(model: AxisModel, n_ticks: int) -> float:
        err = model.fit_error
        base = 0.95 if err.normalized_rmse <= GOOD_FIT_NRMSE else (0.7 if err.normalized_rmse <= 0.05 else 0.4)
        if not err.monotonic:
            base -= 0.3
        base -= 0.03 * max(0, 3 - n_ticks)  # 刻度少 → 降
        return float(max(0.05, min(0.98, base)))
