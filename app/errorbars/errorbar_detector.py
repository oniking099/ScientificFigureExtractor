"""误差棒检测（第二十节）：独立检测，禁止把误差棒长度当数据值。

在 marker 所在的理论 X 垂直条带内寻找细长垂直结构与端帽；
只输出像素坐标，数值转换由 AxisModel 完成。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from ..markers.marker_detector import non_background_mask
from ..models.schemas import Point


@dataclass(frozen=True)
class ErrorbarPixels:
    center: Point
    upper_y: Optional[float]
    lower_y: Optional[float]
    symmetric: bool
    has_caps: bool
    confidence: float
    upper_support: float = 0.
    lower_support: float = 0.

    def endpoint_candidates(self, dx=0., dy=0.):
        from ..workbench.vertical_error import Endpoint
        return [Endpoint(self.center.x + dx, y + dy, "bitmap", support,
                         "局部墨线连接端帽" if support >= .85 else "局部连续细茎终止")
                for y, support in ((self.upper_y, self.upper_support), (self.lower_y, self.lower_support))
                if y is not None]


class ErrorbarDetector:
    def __init__(self, cap_width_ratio: float = 1.6) -> None:
        self._cap_ratio = cap_width_ratio

    @staticmethod
    def hatched_bar_upper_cap(image, bbox, plot):
        """Follow the upward stem only to its first centered horizontal cap."""
        left, top, right, _ = bbox
        width, center = right-left, (left+right)/2
        x0,x1 = max(0,round(center-.43*width)),min(image.shape[1],round(center+.43*width)+1)
        y0,y1 = max(0,int(plot.y1)),min(image.shape[0],int(round(top))+1)
        gray = cv2.cvtColor(image[y0:y1,x0:x1],cv2.COLOR_BGR2GRAY)
        if not gray.size:
            return None
        _, mask = cv2.threshold(gray,0,1,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
        horizontal = cv2.morphologyEx(mask,cv2.MORPH_OPEN,
                                      np.ones((1,max(3,round(.13*width))|1),np.uint8))
        cx = center-x0
        for x,y,w,h,_ in sorted(cv2.connectedComponentsWithStats(horizontal,8)[2][1:],
                                 key=lambda stat:-stat[1]):
            if not (.13*width <= w <= .7*width and h < .08*width and
                    abs(x+(w-1)/2-cx) < .075*width and y+h < y1-y0-1):
                continue
            radius = max(1,round(.055*width))
            stem = mask[y+h:-1, max(0,round(cx)-radius):round(cx)+radius+1]
            if stem.size and stem.any(axis=1).all() and stem.mean(axis=0).max() >= .85:
                return float(y0+y+(h-1)/2)
        return None

    def detect_bar(self, image, bbox, plot) -> Optional[ErrorbarPixels]:
        """Read a thin stem/cap relative to body fill, never follow the body itself."""
        capless = self._capless_bar_stem(image, bbox, plot)
        if capless is not None:
            return capless
        left, top, right, bottom = bbox
        width = right-left
        cx, cy = int(round((left+right)/2)), int(round(top))
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        half = max(2, int(.23*width))
        lo, hi = max(0,cx-half), min(gray.shape[1],cx+half+1)
        center_half = max(1, int(round(.02*width)))
        gap_limit = max(1, int(round(.02*width)))
        contrast = max(4., .06*float(np.ptp(gray)))
        endpoints, supports = [], []
        for direction, limit in ((-1, int(plot.y1)), (1, min(int(bottom),int(plot.y2)))):
            gap = 0
            samples = []
            for y in range(cy+direction, limit, direction):
                if not 0 <= y < gray.shape[0]:
                    break
                row = gray[y,lo:hi]
                mask = row < float(np.percentile(row,80))-contrast
                count = int(mask.sum())
                mid = cx-lo
                centered = mask[max(0,mid-center_half):mid+center_half+1].any()
                # Cross the horizontal body edge, but not a filled vertical body.
                if abs(y-cy) <= max(2, .035*width) and (count > .4*width or np.median(row)<contrast):
                    continue
                if centered and 0 < count < .4*width:
                    gap = 0
                    samples.append((y, count))
                else:
                    gap += 1
                    if gap > gap_limit:
                        break
            # Thick/antialiased caps represent their center, not the farthest
            # dark edge, which systematically inflates both error lengths.
            cap_rows = []
            if samples:
                stem_width = float(np.percentile([count for _, count in samples], 25))
                minimum = max(3., .05*width, self._cap_ratio*stem_width)
                cap_rows = [y for y, count in samples if count >= minimum]
            if cap_rows and abs(cap_rows[-1] - samples[-1][0]) <= max(1, .04 * width):
                terminal = [cap_rows[-1]]
                for y in reversed(cap_rows[:-1]):
                    if abs(y-terminal[-1]) > 1:
                        break
                    terminal.append(y)
                endpoints.append(float(np.mean(terminal)))
                stem_rows = [row for row, count in samples if count < minimum]
                # Require a connecting stem separated from the horizontal body edge.
                supports.append(.95 if stem_rows and abs(terminal[-1] - cy) > max(1, .035*width) else 0.)
            else:
                endpoints.append(None)
                supports.append(0.)
        upper, lower = endpoints
        if upper is None and lower is None:
            return None
        return ErrorbarPixels(center=Point(float(cx),float(top)), upper_y=upper,
                              lower_y=lower, symmetric=False, has_caps=True, confidence=.85,
                              upper_support=supports[0], lower_support=supports[1])

    @staticmethod
    def _capless_bar_stem(image, bbox, plot) -> Optional[ErrorbarPixels]:
        """Two observed ends of one thin stroke, allowing contrast reversal at a bar top."""
        left, top, right, bottom = bbox
        width = right-left
        cx, cy = int(round((left+right)/2)), int(round(top))
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        half = max(2, int(.23*width))
        lo, hi = max(0,cx-half), min(gray.shape[1],cx+half+1)
        if hi-lo < 3:
            return None
        contrast = max(4., .06*float(np.ptp(gray)))
        center_half = max(1, int(round(.04*width)))
        mid = cx-lo
        scans, colors, cap_flags, ends = [], [], [], []
        for direction, limit in ((-1,int(plot.y1)),(1,min(int(bottom),int(plot.y2)))):
            samples, shades, strengths, widths, gap = [], [], [], [], 0
            terminated = False
            for y in range(cy+direction, limit, direction):
                if not 0 <= y < gray.shape[0]:
                    break
                row = gray[y,lo:hi].astype(float)
                background = float(np.median([row[0],row[-1]]))
                mask = np.abs(row-background) > contrast
                center = mask[max(0,mid-center_half):mid+center_half+1]
                count = int(mask.sum())
                if abs(y-cy) <= max(2,.05*width) and count > .4*width:
                    continue
                if center.any() and 0 < count < .65*width:
                    middle = row[max(0,mid-center_half):mid+center_half+1]
                    strongest = int(np.argmax(np.abs(middle-background)))
                    samples.append(y)
                    shades.append(middle[strongest])
                    strengths.append(abs(middle[strongest]-background))
                    widths.append(count)
                    gap=0
                else:
                    gap+=1
                    if gap > max(1,round(.02*width)):
                        terminated = True
                        break
            if not terminated:
                # Reaching the image/plot/body boundary does not observe a stroke end.
                return None
            # Endpoints follow the stroke's visible edge, not its faint resampling fringe.
            if strengths:
                threshold=max(contrast,.5*float(np.percentile(strengths,75)))
                measured=[(y,w) for y,w,strength in zip(samples,widths,strengths) if strength>=threshold]
                samples=[y for y,_ in measured]
            else:
                measured=[]
            caps=[]
            if measured:
                cap_width=max(3.,.12*width,1.6*float(np.percentile([w for _,w in measured],25)))
                cap_rows=[y for y,w in measured if w>=cap_width]
                if cap_rows and abs(cap_rows[-1]-samples[-1])<=max(2,.06*width):
                    caps=[cap_rows[-1]]
                    for y in reversed(cap_rows[:-1]):
                        if abs(y-caps[-1])>1:
                            break
                        caps.append(y)
            cap_flags.append(bool(caps))
            ends.append(float(np.mean(caps)) if caps else (float(samples[-1]) if samples else None))
            scans.append(samples); colors.append(shades)
        if (not all(scans) or sum(map(len,scans)) < max(3,.08*width)
                or abs(float(np.median(colors[0]))-float(np.median(colors[1]))) > 3*contrast):
            return None
        supports = [(.95 if cap else .75) if abs(end-top) > max(1, .05*width) else 0.
                    for cap, end in zip(cap_flags, ends)]
        return ErrorbarPixels(center=Point(float(cx),float(top)),
                              upper_y=ends[0],lower_y=ends[1],
                              symmetric=False,has_caps=any(cap_flags),confidence=.85 if any(cap_flags) else .75,
                              upper_support=supports[0], lower_support=supports[1])

    def detect_at(
        self,
        image: np.ndarray,
        marker_center: Point,
        marker_size: float,
        *,
        plot_y_top: float,
        plot_y_bottom: float,
    ) -> Optional[ErrorbarPixels]:
        """在 marker 正上/正下方寻找垂直误差棒。"""
        strip_half = max(3.0, marker_size * 0.45)
        x_lo = int(max(0, marker_center.x - strip_half))
        x_hi = int(min(image.shape[1], marker_center.x + strip_half + 1))
        if x_hi - x_lo < 2:
            return None

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        mask = non_background_mask(image)

        # 垂直条带内每行的命中宽度（判断端帽：宽度突变增大）
        def run_extent(y: int) -> tuple[float, float]:
            row = mask[max(0, y - 1):y + 2, x_lo:x_hi].max(axis=0)
            xs = np.nonzero(row)[0]
            if len(xs) == 0:
                return (float("nan"), 0.0)
            return (float(xs.min() + x_lo), float(xs.max() - x_lo + 1))

        marker_top = int(marker_center.y - marker_size * 0.75)
        marker_bottom = int(marker_center.y + marker_size * 0.75)

        upper_end = self._scan_direction(mask, x_lo, x_hi, marker_top, -1, int(plot_y_top), marker_size)
        lower_end = self._scan_direction(mask, x_lo, x_hi, marker_bottom, +1, int(plot_y_bottom), marker_size)
        if upper_end is None and lower_end is None:
            return None
        upper_cap = upper_end is not None and self._has_cap(mask, x_lo, x_hi, upper_end)
        lower_cap = lower_end is not None and self._has_cap(mask, x_lo, x_hi, lower_end)
        has_caps = upper_cap or lower_cap
        # 单侧且无端帽 → 大概率是穿过 marker 的数据线，不是误差棒
        if (upper_end is None) != (lower_end is None) and not has_caps:
            return None
        up_span = marker_center.y - upper_end if upper_end is not None else 0.
        low_span = lower_end - marker_center.y if lower_end is not None else 0.
        denom = max(up_span + low_span, 1e-6)
        symmetric = abs(up_span - low_span) / denom < 0.35
        confidence = 0.5 + (0.2 if has_caps else 0.0) + (0.15 if symmetric else 0.0)
        confidence = min(0.9, confidence + 0.1 if (upper_end is not None and lower_end is not None) else 0.0)
        return ErrorbarPixels(
            center=marker_center, upper_y=upper_end, lower_y=lower_end,
            symmetric=symmetric, has_caps=has_caps, confidence=float(confidence),
            upper_support=.9 if upper_cap else 0., lower_support=.9 if lower_cap else 0.,
        )

    def _scan_direction(self, mask, x_lo, x_hi, start_y, direction, boundary, marker_size):
        """从 marker 边缘向外扫，越过 gap 容忍度仍无像素则停止；返回最远连续端点。"""
        gap_tolerance = max(2, int(marker_size * 0.5))
        y = start_y
        gap = 0
        last_hit = None
        while (direction < 0 and y > boundary) or (direction > 0 and y < boundary):
            row = mask[max(0, y - 1):y + 2, x_lo:x_hi].max(axis=0)
            if row.any():
                last_hit = y
                gap = 0
            else:
                gap += 1
                if gap > gap_tolerance:
                    break
            y += direction
        if last_hit is None:
            return None
        return float(last_hit)

    def _has_cap(self, mask, x_lo, x_hi, y: float) -> bool:
        """端帽：端点附近行宽度显著大于条带平均宽度。"""
        y = int(round(y))
        if y < 1 or y >= mask.shape[0] - 1:
            return False
        strip_w = x_hi - x_lo
        row = mask[y - 1:y + 2, x_lo:x_hi].max(axis=0)
        width = float(row.sum())
        return width >= self._cap_ratio * max(2.0, strip_w * 0.35)
