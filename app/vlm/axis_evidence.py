"""Local geometric evidence for explicit model calibration only.

This adapter does not participate in normal OCR, fitting or point extraction.
Coordinates are always in the existing target analysis frame.
"""
from math import hypot, isfinite
import re

import cv2
import numpy as np

from app.workbench.models import CropTransform


def safe_text(value, limit=240):
    """Keep useful human-readable evidence, never endpoint credentials."""
    text = str(value or '')[:2000]
    text = re.sub(r'https?://\S+', '[地址已省略]', text)
    text = re.sub(r'(?i)(bearer\s+|sk-)[\w.\-/+=]+', '[凭据已省略]', text)
    return text[:limit]


def safe_response(data):
    if not isinstance(data, dict):
        return None
    scalar = ('axis_id', 'role', 'side', 'coordinate_space', 'axis_type', 'complete', 'conflict', 'reason',
              'source_id', 'shared_relation', 'scope_ambiguous', 'source_ambiguous', 'scale_note')
    out = {k: safe_text(data[k]) if isinstance(data[k], str) else data[k]
           for k in scalar if isinstance(data.get(k), (str, bool, int, float))}
    def numbers(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
            return float(value)
        if isinstance(value, (list, tuple)):
            return [numbers(v) for v in value[:4]]
        return None
    out['axis_line'] = numbers(data.get('axis_line'))
    out['ticks'] = [{k: safe_text(row[k]) if k in ('text', 'label_space', 'candidate_id', 'status') else numbers(row[k])
                     for k in ('text', 'axis_pixel', 'tick_position', 'label_bbox', 'label_space', 'candidate_id', 'status') if k in row}
                    for row in data.get('ticks', [])[:500] if isinstance(row, dict)] if isinstance(data.get('ticks'), list) else []
    return out


def _inside(point, box, pad=0):
    return box[0]-pad <= point[0] <= box[2]+pad and box[1]-pad <= point[1] <= box[3]+pad


def _frames(segments, box):
    """Independent L-shaped axis frames; no semantic panel splitting or writes."""
    x1, y1, x2, y2 = box
    span = min(x2-x1, y2-y1)
    tol = max(1., .003 * span)
    horizontal = [s for s in segments if abs(s[1]-s[3]) <= tol and s[2]-s[0] > .22*(x2-x1)
                  and _inside(s[:2], box, tol) and _inside(s[2:], box, tol)]
    vertical = [s for s in segments if abs(s[0]-s[2]) <= tol and s[3]-s[1] > .22*(y2-y1)
                and _inside(s[:2], box, tol) and _inside(s[2:], box, tol)]
    found = []
    for h in horizontal:
        for v in vertical:
            if abs(h[0]-v[0]) <= tol and abs(h[1]-v[3]) <= tol:
                b = (v[0], v[1], h[2], h[1])
                if not any(max(abs(a-c) for a, c in zip(b, old)) <= tol*2 for old in found):
                    found.append(b)
    return found


class AxisEvidence:
    def __init__(self, target, panel, image, document=None):
        self.image = image
        self.gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        self.panel = panel
        self.box = tuple(panel.bbox_analysis)
        self.source = 'local_image'
        self.segments = []
        pdf = getattr(document, '_doc', None)
        if pdf is not None:
            page = pdf[target.page_no-1]
            transform = target.transform or CropTransform(target.page_no, target.bbox_pt, target.analysis_dpi)
            for path in page.get_drawings():
                color = path.get('color')
                if path.get('type') not in ('s', 'fs') or color is None or max(color) > .65:
                    continue
                for item in path['items']:
                    pairs = [(item[1], item[2])] if item[0] == 'l' else []
                    if item[0] == 're':
                        r = item[1]
                        pairs = [(r.tl, r.tr), (r.tr, r.br), (r.bl, r.br), (r.tl, r.bl)]
                    for a, b in pairs:
                        a, b = a * page.rotation_matrix, b * page.rotation_matrix
                        ax, ay = transform.page_to_analysis(a.x, a.y)
                        bx, by = transform.page_to_analysis(b.x, b.y)
                        if abs(ax-bx) <= 1 or abs(ay-by) <= 1:
                            self.segments.append((min(ax,bx), min(ay,by), max(ax,bx), max(ay,by)))
            if self.segments:
                self.source = 'pdf_strokes'
        if not self.segments:
            # Local morphology preserves short ticks; never rerun the full detector.
            mask = (self.gray < 160).astype(np.uint8)
            scale = min(self.box[2]-self.box[0], self.box[3]-self.box[1])
            length = max(3, round(.006*scale))
            for vertical in (False, True):
                kernel = np.ones((length, 1) if vertical else (1, length), np.uint8)
                opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
                count, labels, stats, centroids = cv2.connectedComponentsWithStats(opened)
                for x, y, w, h, area in stats[1:]:
                    if (h > 2*w if vertical else w > 2*h):
                        self.segments.append((x+(w-1)/2, y, x+(w-1)/2, y+h-1) if vertical else
                                             (x, y+(h-1)/2, x+w-1, y+(h-1)/2))
            # A short kernel leaves thick touching X/Y spines joined as an L.
            # A second, longer opening separates spines without requiring OCR.
            length=max(5,round(.04*scale))
            for vertical in (False,True):
                kernel=np.ones((length,1) if vertical else (1,length),np.uint8)
                opened=cv2.morphologyEx(mask,cv2.MORPH_OPEN,kernel)
                _,_,stats,_=cv2.connectedComponentsWithStats(opened)
                for x,y,w,h,area in stats[1:]:
                    if (h>4*w if vertical else w>4*h):
                        self.segments.append((x+(w-1)/2,y,x+(w-1)/2,y+h-1) if vertical else
                                             (x,y+(h-1)/2,x+w-1,y+(h-1)/2))
        self.frames = _frames(self.segments, self.box)

    def scope_error(self):
        return '当前组含多个坐标系，请点击“框选单个子图”，框住一张子图及其轴、刻度后确认。' if len(self.frames) > 1 else ''

    def _image_line(self, a, b):
        n = max(2, int(hypot(b[0]-a[0], b[1]-a[1])))
        x = np.linspace(a[0], b[0], n).round().astype(int)
        y = np.linspace(a[1], b[1], n).round().astype(int)
        dark = np.zeros(n, bool)
        radius = max(1, round(.002*min(self.box[2]-self.box[0], self.box[3]-self.box[1])))
        for d in range(-radius, radius+1):
            xx, yy = (x, y+d) if abs(b[0]-a[0]) > abs(b[1]-a[1]) else (x+d, y)
            valid = (xx >= 0) & (xx < self.gray.shape[1]) & (yy >= 0) & (yy < self.gray.shape[0])
            dark[valid] |= self.gray[yy[valid], xx[valid]] < 160
        return float(dark.mean()) >= .9

    def _line(self, group, data):
        role, side = group.role, group.side
        if self.scope_error():
            raise ValueError(self.scope_error())
        if len(self.frames) == 1:
            x1, y1, x2, y2 = self.frames[0]
            line = ((x1, y1 if side == 'top' else y2), (x2, y1 if side == 'top' else y2)) if role == 'x' else (
                (x2 if side == 'right' else x1, y1), (x2 if side == 'right' else x1, y2))
        else:
            try:
                line = tuple(tuple(float(v) for v in p) for p in data['axis_line'])
                assert len(line) == 2 and all(len(p) == 2 and all(map(isfinite, p)) for p in line)
            except (KeyError, TypeError, ValueError, AssertionError):
                raise ValueError('缺少可核验的本子图轴线证据，旧定标保留。') from None
        a, b = line
        along, cross = (0, 1) if role == 'x' else (1, 0)
        span = self.box[2+along]-self.box[along]
        tol = max(1., .003*span)
        if (not all(_inside(p, self.box) for p in line) or abs(a[cross]-b[cross]) > tol
                or abs(a[along]-b[along]) < .2*span or not self._image_line(a, b)):
            raise ValueError('本子图轴线没有足够的局部图像证据，旧定标保留。')
        proposed = data.get('axis_line')
        if proposed is not None and len(self.frames) == 1:
            try:
                if len(proposed) != 2 or any(len(p) != 2 or not all(isfinite(float(v)) for v in p)
                    or abs(float(p[cross])-a[cross]) > tol*2 for p in proposed):
                    raise ValueError()
            except (TypeError, ValueError):
                raise ValueError('模型轴线与本子图实际轴线不一致。') from None
        return line

    def _short_lines(self, group, line):
        a, b = line
        along, cross = (0, 1) if group.role == 'x' else (1, 0)
        low, high = sorted((a[along], b[along]))
        span = high-low
        tol = max(1., .004*span)
        outward = 1 if group.side in ('bottom', 'right') else -1
        positions = []
        for s in self.segments:
            p, q = s[:2], s[2:]
            if abs(p[along]-q[along]) > tol/2:
                continue
            ends = sorted(((p[cross]-a[cross])*outward, (q[cross]-a[cross])*outward))
            length = abs(p[cross]-q[cross])
            pos = (p[along]+q[along])/2
            if (low-tol <= pos <= high+tol and max(1.5,.002*span) <= length <= .04*span
                    and abs(ends[0]) <= tol and ends[1] >= max(1.5,.003*span)):
                if not any(abs(pos-old) <= tol/2 for old in positions):
                    positions.append(pos)
        if not positions and self.source=='local_image':
            # Read outward tick runs beside the known spine; it is not a full-image detector.
            axis=round(a[cross]);start=max(0,round(low));end=min(self.gray.shape[1-along]-1,round(high))
            values=[]
            for pos in range(start,end+1):
                count=0
                for delta in range(max(2,round(.008*span)),max(4,round(.04*span))):
                    q=axis+outward*delta
                    x,y=(pos,q) if along==0 else (q,pos)
                    if 0<=x<self.gray.shape[1] and 0<=y<self.gray.shape[0] and self.gray[y,x]<160:count+=1
                if count>=max(2,round(.006*span)):values.append(pos)
            runs=[]
            for pos in values:
                if not runs or pos>runs[-1][-1]+1:runs.append([pos])
                else:runs[-1].append(pos)
            positions=[float(np.mean(run)) for run in runs if len(run)<=max(4,.015*span)]
        return sorted(positions)

    def _label(self, row, group, pixel, line, *, required):
        bbox = row.get('label_bbox')
        if bbox is None and not required:
            return
        try:
            x1,y1,x2,y2 = map(float, bbox)
            assert all(map(isfinite, (x1,y1,x2,y2)))
        except (ValueError, TypeError, AssertionError):
            raise ValueError('刻度缺少真实文字区域证据。') from None
        box = (x1,y1,x2,y2)
        if not (0 <= x1 < x2 <= self.gray.shape[1] and 0 <= y1 < y2 <= self.gray.shape[0]):
            raise ValueError('刻度文字证据越界。')
        along = 0 if group.role == 'x' else 1
        span = abs(line[1][along]-line[0][along])
        if box[2+along]-box[along] > .35*span or not box[along] <= pixel <= box[2+along]:
            raise ValueError('刻度文字与当前刻度位置没有明确对应。')
        if row.get('label_space') == 'context':
            if group.role != 'x':
                raise ValueError('Y 刻度文字必须属于本子图，不能引用另一子图。')
            # Shared X is labels only; require an independently aligned donor frame.
            frames = _frames(self.segments, (0,0,self.gray.shape[1],self.gray.shape[0]))
            xlo,xhi = sorted((line[0][0],line[1][0]))
            if not any(abs(f[0]-xlo) < .01*span and abs(f[2]-xhi) < .01*span
                       and 0 <= y1-f[3] < .12*span for f in frames):
                raise ValueError('共享 X 文字没有同列对齐的轴证据。')
        elif not (_inside((x1,y1),self.box) and _inside((x2,y2),self.box)):
            raise ValueError('刻度文字不属于本子图。')
        else:
            cross = 1-along
            axis = line[0][cross]
            # Belonging to a panel is not enough: left/right (or top/bottom)
            # labels must occupy that axis's adjacent outward text strip.
            outward = 1 if group.side in ('bottom', 'right') else -1
            edge = box[cross] if outward > 0 else box[2+cross]
            distance = (edge-axis)*outward
            if not -max(1.,.003*span) <= distance <= .18*span:
                raise ValueError('刻度文字不在所选轴侧的相邻文字带，不能借用另一轴或图内文字。')
        crop = (self.gray[int(y1):int(np.ceil(y2)), int(x1):int(np.ceil(x2))] < 160).astype(np.uint8)
        if not crop.size or not .01 < float(crop.mean()) < .7:
            raise ValueError('刻度文字区域没有可靠的局部文字证据。')
        count, labels, stats, centers = cv2.connectedComponentsWithStats(crop)
        # A tight single digit can fill the box width. Reject horizontal rules
        # by their shape instead of rejecting an otherwise valid tight glyph.
        glyphs = [s for s in stats[1:] if s[4] >= max(2, .001*crop.size)
                  and s[3] > max(1, .15*crop.shape[0]) and s[2] < 6*s[3]]
        if not glyphs:
            raise ValueError('刻度文字区域没有可辨认的字符形状证据。')

    def anchor(self, group, data, ticks):
        # In-process identity token: model JSON cannot disable these checks.
        if data.get('_validated_context') is self:
            return self.source + '_context_controls'
        line = self._line(group, data)
        along, cross = (0,1) if group.role == 'x' else (1,0)
        span = abs(line[1][along]-line[0][along])
        found = self._short_lines(group, line)
        gaps = np.diff(found)
        tolerance = min(.025*span, .2*float(min(gaps))) if len(gaps) else .015*span
        tolerance = max(2., tolerance)
        cross_tol = max(2., .015*span)
        used = set()
        for tick, row in zip(ticks, data['ticks']):
            position = tick.image_position
            if position is None or not _inside(position,self.box) or abs(position[cross]-line[0][cross]) > cross_tol:
                raise ValueError('刻度二维位置不在当前子图的真实轴线上。')
            near = [i for i,p in enumerate(found) if abs(p-tick.pixel) <= tolerance]
            if found:
                if len(near) != 1 or near[0] in used:
                    raise ValueError('刻度不能唯一对应本轴短线证据，旧定标保留。')
                used.add(near[0]); tick.pixel = found[near[0]]
            self._label(row, group, tick.pixel, line, required=not found or data.get('coordinate_space') == 'analysis_from_crop')
            if not found:
                box = row['label_bbox']
                center = (box[along]+box[2+along])/2
                if abs(tick.pixel-center) > tolerance:
                    raise ValueError('无短线刻度未对齐真实文字中心。')
                tick.pixel = center
            tick.image_position = (tick.pixel,line[0][1]) if group.role == 'x' else (line[0][0],tick.pixel)
        if found and len(used) != len(found):
            raise ValueError('本轴仍有未对应的可见刻度短线，识别不完整，旧定标保留。')
        return self.source + ('_tick_lines' if found else '_text_region')
