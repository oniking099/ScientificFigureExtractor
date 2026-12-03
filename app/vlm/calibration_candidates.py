"""Image candidates and strict bindings for manual smart calibration only."""
from copy import deepcopy
from io import BytesIO
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import unicodedata

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.workbench.models import AxisGroup, AxisTick, Panel, ReviewState
from app.workbench.recalc import axis_model_of, validate_axis_group
from .axis_evidence import AxisEvidence, safe_text
from .calibration_context import CalibrationIssue
from .propose import to_png

_OCR_ENGINE = None
_OCR_LOCK = threading.Lock()
_ROOT = Path(__file__).resolve().parents[2]
_OCR_VERSION = 'english-v4-angle-rgb-v1'


def canonical(text):
    value = unicodedata.normalize('NFKC', str(text)).replace('−', '-')
    value = value.replace('\\mathrm', '').replace('\\text', '')
    return re.sub(r'[\s_{}()^\\$]', '', value)


def _axis_title(title, unit):
    title = safe_text(title,200).strip()
    match = re.fullmatch(r'(.+?)\s*[（(]([^（）()]+)[）)]',title)
    if unit and match and canonical(match[2])==canonical(unit):
        return match[1].strip()
    return title


def _plain(value):
    if isinstance(value, dict):
        return {k:_plain(v) for k,v in value.items() if not k.startswith('_')}
    if isinstance(value, (list,tuple)):
        return [_plain(v) for v in value]
    return value


def _ocr(image):
    """Reuse installed English weights; no download or global OCR mutation."""
    global _OCR_ENGINE
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    identity = hashlib.sha256(buffer.getvalue()).hexdigest()
    cache = _ROOT/'.tmp/smart_calibration/ocr'
    cache.mkdir(parents=True, exist_ok=True)
    path = cache/(identity+'.json')
    with _OCR_LOCK:
        if path.exists():
            result = json.loads(path.read_text(encoding='utf-8'))
            if result.get('image_sha256') == identity and result.get('processing_version') == _OCR_VERSION:
                return result['items']
        if _OCR_ENGINE is None:
            import sys
            base = Path.home()/'.paddleocr/whl'
            paths = dict(det=base/'det/en/en_PP-OCRv3_det_infer',
                         rec=base/'rec/en/en_PP-OCRv4_rec_infer',
                         cls=base/'cls/ch_ppocr_mobile_v2.0_cls_infer')
            if getattr(sys, 'frozen', False):
                paths = {role:Path(sys.executable).parent/'ocr-models'/role for role in paths}
            if any(not (p/name).is_file() for p in paths.values()
                   for name in ('inference.pdmodel','inference.pdiparams')):
                return []
            from paddleocr import PaddleOCR
            _OCR_ENGINE = PaddleOCR(use_angle_cls=True,lang='en',use_gpu=False,show_log=False,
                                   **{role+'_model_dir':str(path) for role,path in paths.items()})
        result = _OCR_ENGINE.ocr(np.asarray(image.convert('RGB')),cls=True)
        items = [dict(box=row[0],text=row[1][0],confidence=float(row[1][1]))
                 for page in result if page for row in page]
        path.write_text(json.dumps(dict(image_sha256=identity,processing_version=_OCR_VERSION,items=items),ensure_ascii=False),encoding='utf-8')
        return items


def _bands(indices):
    ids = np.asarray(indices)
    return [[int(v[0]),int(v[-1])] for v in np.split(ids,np.where(np.diff(ids)>1)[0]+1) if len(v)]


def _frames(image):
    """Measure this VLM-selected local region, never run the global splitter."""
    h,w = image.shape[:2]
    mask = (image.max(2)<130).astype('uint8')
    lines = {}
    for role,kernel in [('h',np.ones((1,max(3,round(w*.15))),'uint8')),
                        ('v',np.ones((max(3,round(h*.15)),1),'uint8'))]:
        opened = cv2.morphologyEx(mask,cv2.MORPH_OPEN,kernel)
        _,_,stats,_ = cv2.connectedComponentsWithStats(opened)
        lines[role] = [list(map(int,s[:4])) for s in stats[1:]
                       if (s[2]>w*.25 and s[3]<h*.02 if role=='h' else s[3]>h*.2 and s[2]<w*.02)]
    frames = []
    for left in lines['v']:
        lx = left[0]+(left[2]-1)/2
        rights = sorted((r for r in lines['v'] if r[0]-left[0]>w*.15
            and min(r[1]+r[3],left[1]+left[3])-max(r[1],left[1])>h*.15),key=lambda r:r[0])
        if not rights:
            continue
        right = rights[0]
        rx = right[0]+(right[2]-1)/2
        lo,hi = max(left[1],right[1]),min(left[1]+left[3]-1,right[1]+right[3]-1)
        tolerance = max(left[2],right[2])
        edges = sorted((s for s in lines['h'] if s[0]<=lx+left[2] and s[0]+s[2]-1>=rx-right[2]
            and lo-tolerance<=s[1]+(s[3]-1)/2<=hi+tolerance),key=lambda s:s[1])
        for top,bottom in zip(edges,edges[1:]):
            ty,by = top[1]+(top[3]-1)/2,bottom[1]+(bottom[3]-1)/2
            if by-ty>h*.15:
                frames.append(dict(box=[lx,ty,rx,by],left=left,right=right,top=top,bottom=bottom))
    return frames


def _profile_bands(gray, axis, lo, hi, a0, a1, threshold=160):
    """Rows (axis=0) or columns (axis=1) whose ink coverage over [a0,a1) reaches one half."""
    lo,hi=max(0,math.floor(lo)),min(gray.shape[axis],math.ceil(hi))
    a0,a1=max(0,math.floor(a0)),min(gray.shape[1-axis],math.ceil(a1))
    if hi<=lo or a1<=a0:
        return []
    ink=(gray[lo:hi,a0:a1] if axis==0 else gray[a0:a1,lo:hi])<threshold
    covered=np.flatnonzero(ink.mean(axis=1 if axis==0 else 0)>=.5)
    return [[lo+a,lo+z] for a,z in _bands(covered)]


def _band_center(gray, axis, band, a0, a1):
    """Darkness-weighted centre of one measured line, in pixel coordinates."""
    a,z=band
    a0,a1=max(0,math.floor(a0)),min(gray.shape[1-axis],math.ceil(a1))
    region=(255-gray[a:z+1,a0:a1].astype(float)) if axis==0 else (255-gray[a0:a1,a:z+1].astype(float)).T
    weights=region.mean(axis=1)
    return float(a+(weights*np.arange(len(weights))).sum()/weights.sum()) if weights.sum()>0 else (a+z)/2


def _ink_run(mask, seed, gap=3):
    """Ink segment containing the seed, bridging gaps of at most `gap` pixels."""
    n=mask.size
    seed=int(round(seed))
    if not 0<=seed<n or not mask[seed]:
        return None
    start,miss=seed,0
    while start>0 and miss<=gap:
        start-=1
        miss=0 if mask[start] else miss+1
    start+=miss
    end,miss=seed,0
    while end<n-1 and miss<=gap:
        end+=1
        miss=0 if mask[end] else miss+1
    return [int(start),int(end-miss)]


def _measure_spines(image, box):
    """Measure the straight spines of an open frame beside the model's coarse box.

    Rows and columns are scored by continuous ink instead of a morphological opening,
    so thin grey anti-aliased lines survive and a blob's bounding centre is never a
    line.  A frame is returned only where a horizontal and a vertical line cross.
    """
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY) if image.ndim==3 else image
    l,t,r,b=box
    w,h=r-l,b-t
    if w<=0 or h<=0:
        return {}
    cx,cy=(l+r)/2,(t+b)/2
    cross=max(3,.01*min(w,h))
    found={}
    x0,x1=l+.05*w,r-.05*w
    for side,lo,hi in (('bottom',cy,b+.35*h),('top',t-.35*h,cy)):
        thin=max(3,math.ceil(.02*h))
        lines=[]
        for band in _profile_bands(gray,0,lo,hi,x0,x1):
            if band[1]-band[0]>=thin:
                continue
            # A grey anti-aliased line drifts between adjacent rows; follow it within two pixels.
            run=_ink_run((gray[max(0,band[0]-2):band[1]+3]<160).any(axis=0),cx)
            if run and run[1]-run[0]>=.5*w:
                lines.append(dict(center=_band_center(gray,0,band,x0,x1),band=band,extent=run))
        if lines:
            found[side]=(max if side=='bottom' else min)(lines,key=lambda v:v['center'])
    bottom,top=found.get('bottom'),found.get('top')
    y_lo,y_hi=t+.05*h,(bottom['center']-.02*h) if bottom else b-.05*h
    for side,nominal,lo,hi in (('left',l,l-.35*w,cx),('right',r,cx,r+.35*w)):
        thin=max(3,math.ceil(.02*w))
        lines=[]
        for band in _profile_bands(gray,1,lo,hi,y_lo,y_hi):
            if band[1]-band[0]>=thin or abs((band[0]+band[1])/2-nominal)>max(10,.03*w):
                continue
            run=_ink_run((gray[:,max(0,band[0]-2):band[1]+3]<160).any(axis=1),cy)
            if not run or run[1]-run[0]<.5*h:
                continue
            center=_band_center(gray,1,band,y_lo,y_hi)
            if not all(spine['extent'][0]-cross<=center<=spine['extent'][1]+cross
                       and run[0]-cross<=spine['center']<=run[1]+cross for spine in (bottom,top) if spine):
                continue
            # A side spine spans the frame height; a bar outline stops far below the frame top.
            tops=[ref for ref in (top['center'] if top else None,
                                  found['left']['extent'][0] if side=='right' and 'left' in found else None)
                  if ref is not None]
            if any(abs(run[0]-ref)>max(cross,.06*h) for ref in tops):
                continue
            lines.append(dict(center=center,band=band,extent=run))
        if lines:
            found[side]=(min if side=='left' else max)(lines,key=lambda v:v['center'])
    if not ('bottom' in found or 'top' in found) or not ('left' in found or 'right' in found):
        return {}
    measured=[l,t,r,b]
    for index,side in ((0,'left'),(1,'top'),(2,'right'),(3,'bottom')):
        if side in found:
            measured[index]=found[side]['center']
    vertical=found.get('left') or found.get('right')
    horizontal=found.get('bottom') or found.get('top')
    # An unmeasured edge takes the end of the line that really stops there.
    if 'top' not in found and vertical:
        measured[1]=vertical['extent'][0]
    if 'bottom' not in found and vertical:
        measured[3]=vertical['extent'][1]
    if 'left' not in found and horizontal:
        measured[0]=horizontal['extent'][0]
    if 'right' not in found and horizontal:
        measured[2]=horizontal['extent'][1]
    return dict(box=measured,spines=found)


def _local_box(context, image_id, box):
    transform = context.transforms[image_id]
    ox,oy = transform.sub_origin
    scale = transform.sub_scale
    return [(box[0]-ox)*scale,(box[1]-oy)*scale,(box[2]-ox)*scale,(box[3]-oy)*scale]


def _independent_open_frame(image, measured, small_box):
    """Distinguish a small unscaled enclosure from a competing set of axes."""
    from .calibration_context import _line

    box = measured['box']
    if any(small_box[i+2] - small_box[i] >= .5 * (box[i+2] - box[i]) for i in (0, 1)):
        return False

    opposite = {'bottom': 'top', 'top': 'bottom', 'left': 'right', 'right': 'left'}

    def has_ticks(bounds, sides, *, check_inward=False):
        evidence = AxisEvidence(None, Panel(bbox_analysis=tuple(bounds)), image, None)
        for side in sides:
            role = 'x' if side in ('bottom', 'top') else 'y'
            line = _line(bounds, role, side)
            along = 0 if role == 'x' else 1
            lo, hi = bounds[along], bounds[along+2]
            margin = .025 * (hi - lo)
            # Probe both directions on an inset. Its two corners alone can
            # look like inward ticks when the short-line fallback scans ink.
            for direction in (side, opposite[side]) if check_inward else (side,):
                ticks = evidence._short_lines(AxisGroup(role=role, side=direction), line)
                if len(ticks) >= 2 and any(lo + margin < p < hi - margin for p in ticks):
                    return True
        return False

    return (not has_ticks(small_box, opposite, check_inward=True)
            and has_ticks(box, measured['spines']))


def _measured_frame(context, row, image_id=None):
    image_id = image_id or ('page' if row.get('source_image_id')=='page' else 'analysis')
    image = context.images[image_id]
    box = _local_box(context,image_id,row['bbox'])
    l,t,r,b = box
    margin = .1*min(r-l,b-t)
    bounds = [max(0,math.floor(l-margin)),max(0,math.floor(t-margin)),
              min(image.shape[1],math.ceil(r+margin)),min(image.shape[0],math.ceil(b+margin))]
    x,y,right,bottom = bounds
    frames = _frames(image[y:bottom,x:right])
    for frame in frames:
        frame['box'] = [frame['box'][0]+x,frame['box'][1]+y,frame['box'][2]+x,frame['box'][3]+y]
        for side in ('left','right','top','bottom'):
            frame[side][0] += x
            frame[side][1] += y
    if not frames:
        local_panel = Panel(bbox_analysis=tuple(bounds))
        evidence = AxisEvidence(context.target,local_panel,image,None)
        frames = [dict(box=list(value)) for value in evidence.frames]
    def overlap(frame):
        a=frame['box']
        area=max(0,min(r,a[2])-max(l,a[0]))*max(0,min(b,a[3])-max(t,a[1]))
        return area/max(1.,(r-l)*(b-t)+(a[2]-a[0])*(a[3]-a[1])-area)
    ranked=sorted(frames,key=overlap,reverse=True)
    uncertain=not ranked or overlap(ranked[0])<.55 or len(ranked)>1 and overlap(ranked[0])-overlap(ranked[1])<.05
    frame=dict(box=box,geometry_pending=True) if uncertain else ranked[0]
    if uncertain and len(ranked) <= 1:
        # A legend can be the only closed rectangle in a plot with open axes.
        # Require independent spine and tick evidence before setting it aside.
        measured=_measure_spines(image,box)
        if measured and (not ranked or (
                overlap(measured) >= .55 and _independent_open_frame(image, measured, ranked[0]['box']))):
            frame=dict(box=measured['box'],open_frame=True,open_spines=measured['spines'])
            if ranked:
                frame['excluded_small_box'] = [float(v) for v in ranked[0]['box']]
    frame['box_analysis']=context.box(image_id,frame['box'])
    return image_id,frame


def _spine_band(image, frame, group):
    l,t,r,b=frame['box']
    along,cross=(0,1) if group.role=='x' else (1,0)
    span=(r-l) if along==0 else (b-t)
    nominal=(b if group.side=='bottom' else t) if along==0 else (l if group.side=='left' else r)
    radius=max(3,math.ceil(.012*span))
    start,end=math.ceil(frame['box'][along]),math.floor(frame['box'][along+2])
    mask=(image.max(2)<130).astype('uint8')
    kernel=np.ones((1,max(3,round(.3*span))),'uint8') if along==0 else np.ones((max(3,round(.3*span)),1),'uint8')
    opened=cv2.morphologyEx(mask,cv2.MORPH_OPEN,kernel)
    found=[]
    for coordinate in range(max(0,math.floor(nominal-radius)),min(image.shape[cross^1]-1,math.ceil(nominal+radius))+1):
        strip=opened[coordinate,start:end+1] if along==0 else opened[start:end+1,coordinate]
        if strip.size and float(strip.mean())>.65:
            found.append(coordinate)
    groups=_bands(found)
    if not groups:
        raise ValueError('局部原图未找到稳定的对应轴线。')
    return min(groups,key=lambda v:abs(sum(v)/2-nominal))


def _prepare_axis(context, row, group, image_id=None):
    image_id,frame=_measured_frame(context,row,image_id)
    image=context.images[image_id]
    l,t,r,b=frame['box']
    margin=.065*min(r-l,b-t)
    if group.role=='x':
        edge=t if group.side=='top' else b
        bounds=[max(0,math.floor(l-margin)),max(0,math.floor(edge-3*margin)),
                min(image.shape[1],math.ceil(r+margin)),min(image.shape[0],math.ceil(edge+3*margin))]
    else:
        edge=r if group.side=='right' else l
        bounds=[max(0,math.floor(edge-(3 if group.side=='right' else 6)*margin)),max(0,math.floor(t-margin)),
                min(image.shape[1],math.ceil(edge+(6 if group.side=='right' else 3)*margin)),min(image.shape[0],math.ceil(b+margin))]
    full=Image.open(BytesIO(to_png(image))).convert('RGB')
    raw=full.crop(bounds)
    ocr=_ocr(raw)
    sizes=[]
    for item in ocr:
        points=item['box']
        width=max(p[0] for p in points)-min(p[0] for p in points)
        height=max(p[1] for p in points)-min(p[1] for p in points)
        sizes.append(width if height>2*width else height)
    text_h=float(np.median([n for n in sizes if n>0])) if sizes else margin
    measured=frame.get('open_spines',{}).get(group.side) if frame.get('open_frame') else None
    try:
        if frame.get('geometry_pending') and not measured:
            raise ValueError('整体轴框未确定')
        low,high=_spine_band(image,frame,group)
    except ValueError:
        if measured:
            # The measured open spine is its own band: grey lines fail the <130 probe.
            low,high=measured['band']
            frame['geometry_pending']=False
        else:
            # The VLM still sees the original strip and may request one detail read;
            # an approximate box never creates an adoptable position candidate.
            low=high=(b if group.side=='bottom' else t) if group.role=='x' else (r if group.side=='right' else l)
            frame['geometry_pending']=True
    center=(low+high)/2
    along=0 if group.role=='x' else 1
    outward=1 if group.side in ('bottom','right') else -1
    black=image.max(2)<130
    # An end tick straddles the frame centreline. Include its full native ink
    # band instead of clipping half the stroke at the nominal plot boundary.
    padding = math.ceil(high-low+1)
    search = range(max(0,math.floor(frame['box'][along])-padding),
                   min(image.shape[along^1],math.ceil(frame['box'][along+2])+padding+1)) if not frame.get('geometry_pending') else ()
    def connected_bands(direction, mask=black):
        edge=high+1 if direction==1 else low-1
        found=[]
        for position in search:
            run=0
            for delta in range(max(3,math.ceil(text_h*.65))):
                cross=edge+delta*direction
                x,y=(position,cross) if along==0 else (cross,position)
                if not (0<=y<mask.shape[0] and 0<=x<mask.shape[1]) or not mask[y,x]:
                    break
                run+=1
            if run>=max(2,round(text_h*.06)):
                found.append(position)
        return [(a,z) for a,z in _bands(found) if a<=frame['box'][along+2] and z>=frame['box'][along]]
    bands=connected_bands(outward)
    mixed_ink = False
    span=frame['box'][along+2]-frame['box'][along]
    def has_interior(rows):
        return any(frame['box'][along]+.025*span<(a+z)/2<frame['box'][along+2]-.025*span for a,z in rows)
    inward,ink_source=False,'axis_connected_original_ink'
    if frame.get('open_frame'):
        # Grey and dark ticks can share a spine. Require a local label beside
        # each additional band and keep the original if distinct strokes merge.
        grey = connected_bands(outward, image.max(2) < 160)
        extra = [(a, z) for a, z in grey if not any(a <= lo <= z for lo, _ in bands)]
        def beside_label(a, z):
            mid = (a + z) / 2 - bounds[along]
            return any(min(p[along] for p in item['box']) <= mid <= max(p[along] for p in item['box'])
                       for item in ocr)
        if not has_interior(bands) or (extra and len(grey) == len(bands) + len(extra)
                                      and all(beside_label(a, z) for a, z in extra)):
            mixed_ink = has_interior(bands)
            bands = grey
            ink_source = 'axis_connected_lenient_ink'
    elif not has_interior(bands):
        inside = connected_bands(-outward)
        if has_interior(inside):
            bands, inward = inside, True
    transform=context.transforms[image_id]
    positions=[]
    if mixed_ink:
        # A threshold can retain just one side of a faint stroke. Measure
        # the native darkness around each band without enlarging its tolerance.
        gray = image.max(2)
        width = max(2, high - low + 1)
        cross = (low - 2 * width, low) if outward < 0 else (high + 1, high + 1 + 2 * width)
    for index,(a,z) in enumerate(bands,1):
        pixel=(a+z)/2
        if mixed_ink:
            radius = max(width, z - a + 1)
            support = (max(0, a - radius), min(gray.shape[1-along] - 1, z + radius))
            measured_center = _band_center(gray, 1-along, support, *cross)
            if a - .5 <= measured_center <= z + .5:
                pixel = measured_center
        point=[pixel,center] if along==0 else [center,pixel]
        world=context.point(image_id,point)
        origin=transform.sub_origin[along]
        positions.append(dict(id=f'P{index}',pixel_analysis=world[along],position_analysis=list(world),
            position_image=point,stroke_band_analysis=[a/transform.sub_scale+origin,z/transform.sub_scale+origin],
            source=ink_source,tolerance=((z-a)/2+.5)/transform.sub_scale))
        if inward:
            positions[-1]['sampling_direction']='inward'
    texts=[]
    for item in ocr:
        points=item['box']
        local=[min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)]
        box=[local[0]+bounds[0],local[1]+bounds[1],local[2]+bounds[0],local[3]+bounds[1]]
        cross_center=(box[along^1]+box[(along^1)+2])/2
        if (cross_center-center)*outward < -text_h*.6:
            continue
        texts.append(dict(box_local=local,box_image=box,box_analysis=context.box(image_id,box),
                          ocr_draft=item['text'],confidence=item['confidence']))
    texts.sort(key=lambda v:(v['box_local'][along]+v['box_local'][along+2],v['box_local'][along^1]))
    for index,text in enumerate(texts,1):
        text['id']=f'T{index}'
    line=[[l,center],[r,center]] if along==0 else [[center,t],[center,b]]
    candidate = dict(version=1,panel=row['id'],axis='X' if along==0 else ('Y_right' if group.side=='right' else 'Y_left'),
                role=group.role,side=group.side,image_id=image_id,frame=frame,crop=bounds,
                text_height=text_h,texts=texts,positions=positions,
                axis_line_analysis=[list(context.point(image_id,p)) for p in line],
                source_image_sha256=hashlib.sha256(to_png(image)).hexdigest(),
                shared_source_id='',_raw=raw,_full=full,_context=context)
    _detail_text_regions(candidate,candidate,[dict(bounds=[0,0,raw.width,raw.height])])
    return candidate


def _register_shared(source, receiver, context):
    if source['image_id']!=receiver['image_id']:
        return []
    along=0 if receiver['role']=='x' else 1
    cross=along^1
    s,d=source['frame']['box'],receiver['frame']['box']
    if any(abs(s[i]-d[i])>1 for i in (along,along+2)):
        return []
    image=context.images[receiver['image_id']]
    black=image.max(2)<130
    start,finish=round(min(s[cross],d[cross])),round(max(s[cross+2],d[cross+2]))
    continuity=[]
    for edge in (d[along],d[along+2]):
        lo,hi=max(0,int(edge)-2),min(black.shape[1 if along==0 else 0],int(edge)+3)
        samples=black[start:finish+1,lo:hi] if along==0 else black[lo:hi,start:finish+1]
        density=float(np.any(samples,axis=1 if along==0 else 0).mean()) if samples.size else 0.
        if density<.995:
            return []
        continuity.append(dict(edge=edge,start=start,finish=finish,density=density))
    scale=(d[along+2]-d[along])/(s[along+2]-s[along])
    offset=d[along]-scale*s[along]
    transform=context.transforms[receiver['image_id']]
    line=receiver['axis_line_analysis']
    fixed=(line[0][cross]-transform.sub_origin[cross])*transform.sub_scale
    positions=[]
    for row in source['positions']:
        local=row['position_image'][along]*scale+offset
        point=[local,fixed] if along==0 else [fixed,local]
        world=context.point(receiver['image_id'],point)
        uncertainty=abs(scale)*row['tolerance']
        if uncertainty>max(.5/transform.sub_scale,source['text_height']/transform.sub_scale*.05):
            return []
        positions.append(dict(id=f'P{len(positions)+1}',pixel_analysis=world[along],position_analysis=list(world),
            position_image=point,tolerance=uncertainty,source='verified_continuous_frame_registration',
            source_position_id=row['id']))
    receiver['registration']=dict(source_panel=source['panel'],receiver_panel=receiver['panel'],
                                  scale=scale,offset=offset,continuous_spines=continuity)
    return positions


def build_axis_candidates(panel, group, context):
    layout=panel.collection['smart_layout']
    current=layout['unit']
    candidate=_prepare_axis(context,current,group)
    candidate['_owner_panel']=panel
    candidate['version']=layout.get('version',1)
    spec=next(a for a in current['axes'] if (a['role'],a['side'])==(group.role,group.side))
    shared=spec.get('shared')
    if not shared:
        return candidate
    catalog={row['id']:row for row in layout['units']+layout['references']}
    trail=[]
    while shared:
        identity=shared['source_id']
        if identity in trail or identity not in catalog:
            raise ValueError('共享轴来源循环或丢失。')
        trail.append(identity)
        source_row=catalog[identity]
        source_spec=next(a for a in source_row['axes'] if (a['role'],a['side'])==(group.role,group.side))
        shared=source_spec.get('shared')
    source=_prepare_axis(context,source_row,group)
    along=0 if group.role=='x' else 1
    box=candidate['frame']['box_analysis']
    # A continuing frame corner is not a local numeric tick. Transfer only after
    # checking continuous original spines and recording the actual transform.
    interior=[p for p in candidate['positions'] if box[along]+.025*(box[along+2]-box[along])
              <p['pixel_analysis']<box[along+2]-.025*(box[along+2]-box[along])]
    if not interior:
        candidate['positions']=_register_shared(source,candidate,context)
    candidate['texts']=[dict(row,id='SRC:'+row['id']) for row in source['texts']]
    candidate['positions']=[dict(row,id='DST:'+row['id']) for row in candidate['positions']]
    candidate.update(source_axis=source,shared_source_id=source['panel'],shared_chain=trail)
    return candidate


def _png(image):
    stream=BytesIO()
    image.save(stream,format='PNG')
    return stream.getvalue()


def marked_png(candidate, *, prefix='', references=None, text_only=False):
    image=candidate['_raw'].copy()
    draw=ImageDraw.Draw(image)
    font=ImageFont.truetype('arial.ttf',max(14,round(candidate['text_height']*.55)))
    if not candidate.get('shared_source_id'):
        for row in candidate['texts']:
            l,t,r,b=row['box_local']
            draw.rectangle((l-1,t-1,r+1,b+1),outline='#b04a00',width=1)
            draw.text((l,max(0,t-candidate['text_height']*.7)),prefix+row['id'],font=font,fill='#b04a00')
    if not text_only:
        rows=candidate['positions'] if references is None else references
        color='#006baf' if references is None else '#ad0060'
        transform=candidate['_context'].transforms[candidate['image_id']]
        for row in rows:
            x,y=row['position_analysis']
            x=(x-transform.sub_origin[0])*transform.sub_scale-candidate['crop'][0]
            y=(y-transform.sub_origin[1])*transform.sub_scale-candidate['crop'][1]
            if candidate['role']=='x':
                draw.line((x,2,x,y-7),fill=color,width=1)
                point=(x+5,max(0,y-1.8*candidate['text_height']))
            else:
                end=image.width-2 if candidate['side']=='left' else 2
                start=x+7 if candidate['side']=='left' else x-7
                draw.line((start,y,end,y),fill=color,width=1)
                point=(max(0,min(x+22,image.width-70)),max(0,y-.8*candidate['text_height']))
            draw.text(point,prefix+row['id'],font=font,fill=color)
    return _png(image)


def _multiplier_value(text):
    from .model_calibration import _numeric_label
    text=str(text).strip()
    if not re.match(r'^[×x*]\s*',text):
        return None
    return _numeric_label(re.sub(r'^[×x*]\s*','',text))


def _bind_multiplier(candidate, reading, factor):
    note=reading.get('multiplier_evidence')
    if factor==1 and not note:
        return None
    if not isinstance(note,dict) or _multiplier_value(note.get('raw_text',''))!=factor:
        raise ValueError('倍率必须绑定原图文字区域及可解析原文。')
    text=next((t for t in candidate['texts'] if t['id']==note.get('text_id')),None)
    source=candidate.get('source_axis',candidate)
    context=source.get('_context')
    if text is None or context is None or 'box_image' not in text:
        raise ValueError('倍率文字区域未出现在当前原图候选中。')
    bounds=context.visible_box(source['image_id'],text['box_image'])
    frame=source['frame'].get('box_analysis',source['frame']['box'])
    margin=.25*max(frame[2]-frame[0],frame[3]-frame[1])
    if not all(frame[k]-margin<=bounds[k]<bounds[k+2]<=frame[k+2]+margin for k in (0,1)):
        raise ValueError('倍率文字区域不属于当前轴或共享来源。')
    return dict(text_id=note['text_id'],raw_text=str(note['raw_text']),factor=factor,
                bbox_analysis=bounds,image_id=source['image_id'],
                image_sha256=hashlib.sha256(to_png(context.images[source['image_id']])).hexdigest(),
                ocr_draft=text.get('ocr_draft',''))


def _local_text_misses(candidate, reading):
    """Check numeric label locality; never use the text centre as a tick."""
    if candidate.get('shared_source_id') or reading.get('axis_type') != 'numeric':
        return []
    along = 0 if candidate['role'] == 'x' else 1
    texts = {t['id']:t for t in candidate['texts']}
    positions = {p['id']:p for p in candidate['positions']}
    scale = candidate['_context'].transforms[candidate['image_id']].sub_scale
    margin = candidate['text_height'] / scale
    misses = []
    for tick in reading.get('ticks', []):
        text, position = texts.get(tick.get('text_id')), positions.get(tick.get('position_id'))
        if text is None or position is None:
            continue  # Unknown IDs remain a hard protocol error at binding.
        bounds = text['box_analysis']
        if not bounds[along]-margin <= position['pixel_analysis'] <= bounds[along+2]+margin:
            misses.append(dict(text_id=text['id'], position_id=position['id']))
    return misses


def _binding_detail_region(candidate, misses):
    along = 0 if candidate['role'] == 'x' else 1
    transform = candidate['_context'].transforms[candidate['image_id']]
    selected = {m['position_id'] for m in misses}
    pixels = [(p['pixel_analysis']-transform.sub_origin[along])*transform.sub_scale-candidate['crop'][along]
              for p in candidate['positions'] if p['id'] in selected]
    size = candidate['_raw'].size[along]
    padding = 2*candidate['text_height']
    box = [0.,0.,1000.,1000.]
    box[along] = 1000*max(0,min(pixels)-padding)/size
    box[along+2] = 1000*min(size,max(pixels)+padding)/size
    return [dict(image_index=1, bbox_norm=box,
                 reason='文字区域与所指刻度沿轴位置不对应，需要局部重读真实文字及几何。')]


def fit_bound_unit(panel, response, context, engine):
    from .model_calibration import _numeric_label
    if response.get('unit_id')!=panel.panel_id or response.get('uncertainties'):
        raise ValueError('定标候选身份不符或尚未读清。')
    rows=response.get('candidate_axes',[])
    if len(rows)!=len(panel.axis_groups) or {r.get('axis_id') for r in rows}!={g.group_id for g in panel.axis_groups}:
        raise ValueError('候选未逐轴对应当前子图。')
    result=deepcopy(panel)
    for group in result.axis_groups:
        row=next(r for r in rows if r['axis_id']==group.group_id)
        candidate,reading=row['candidates'],row['observation']
        if (row['role'],row['side'])!=(group.role,group.side) or reading.get('status')!='ok' or reading.get('needs_detail'):
            raise ValueError('轴角色或候选指认尚未确定。')
        if _local_text_misses(candidate, reading):
            raise ValueError('文字区域与刻度位置不对应，不能采用其他位置或子图的文字。')
        kind,scale=reading.get('axis_type'),reading.get('scale')
        if kind not in ('numeric','category') or scale not in ('linear','log10','ln','category') or (kind=='category')!=(scale=='category'):
            raise ValueError('轴型与尺度冲突。')
        factor=float(reading.get('multiplier',1))
        if not math.isfinite(factor) or factor<=0 or kind=='category' and factor!=1:
            raise ValueError('轴倍率无效。')
        scale_note=_bind_multiplier(candidate,reading,factor)
        shared=candidate.get('shared_source_id','')
        if shared:
            elements=reading.get('shared_elements',[])
            if (str(reading.get('source_panel','')).strip('()（） ')!=shared
                    or str(reading.get('receiver_panel','')).strip('()（） ')!=candidate['panel']
                    or not isinstance(elements,list) or not elements
                    or kind=='category' and ('categories' not in elements or set(elements)&{'tick_labels','scale'})
                    or kind=='numeric' and ('categories' in elements or not set(elements)&{'tick_labels','scale'})):
                raise ValueError('共享来源、轴型或共享内容不一致。')
        positions={p['id']:p for p in candidate['positions']}
        texts={t['id']:t for t in candidate['texts']}
        observations=[]
        along=0 if group.role=='x' else 1
        line=candidate['axis_line_analysis']
        for item in reading.get('ticks',[]):
            if not positions:
                raise ValueError('本轴未检出任何刻度短线位置，模型没有可指认的位置；本次未采用。')
            if item.get('position_id') not in positions or item.get('text_id') not in texts:
                raise ValueError('模型指认了未知文字或位置候选。')
            p,t=positions[item['position_id']],texts[item['text_id']]
            text=safe_text(item.get('raw_text'),200).strip()
            if not text or text=='UNREADABLE':
                raise ValueError('刻度文字未读清。')
            pixel=float(p['pixel_analysis'])
            tolerance=float(p['tolerance'])
            position=p['position_analysis']
            if (not math.isfinite(pixel) or not math.isfinite(tolerance) or tolerance<=0
                    or abs(position[along]-pixel)>1e-7 or abs(position[along^1]-line[0][along^1])>max(.5,tolerance)
                    or not min(line[0][along],line[1][along])-tolerance<=pixel<=max(line[0][along],line[1][along])+tolerance):
                raise ValueError('候选像素不属于当前轴。')
            value=_numeric_label(text) if kind=='numeric' else None
            if kind=='numeric' and (value is None or not math.isfinite(value)):
                raise ValueError('刻度原文不能解析为数值。')
            observations.append(dict(text_id=item['text_id'],position_id=item['position_id'],raw_text=text,
                pixel=pixel,position_analysis=list(position),tolerance=tolerance,
                value=value*factor if value is not None else None,label_bbox=t['box_analysis']))
        observations.sort(key=lambda r:r['pixel'])
        if (len(observations)<2 or len({r['position_id'] for r in observations})!=len(observations)
                or len({r['text_id'] for r in observations})!=len(observations)
                or any(a['pixel']>=b['pixel'] for a,b in zip(observations,observations[1:]))):
            raise ValueError('刻度或类别缺失、重复或位置重合。')
        anchors=[]
        supplied_anchors=reading.get('anchors',[])
        if not isinstance(supplied_anchors,list):
            raise ValueError('锚点必须是位置编号数组。')
        for anchor in supplied_anchors:
            if isinstance(anchor,dict):
                if not set(anchor)<={'position_id','text_id','raw_text'}:
                    raise ValueError('锚点对象包含未知字段。')
                matched=[r for r in observations if r['position_id']==anchor.get('position_id')]
                if (len(matched)!=1 or anchor.get('text_id')!=matched[0]['text_id']
                        or 'raw_text' in anchor and canonical(anchor['raw_text'])!=canonical(matched[0]['raw_text'])):
                    raise ValueError('锚点对象的文字与位置身份不对应。')
                anchor=anchor['position_id']
            if not isinstance(anchor,str):
                raise ValueError('锚点位置编号格式无效。')
            anchors.append(anchor)
        accepted={r['position_id'] for r in observations}
        rejected=reading.get('rejected_position_ids',[])
        reasons=reading.get('position_rejections',[])
        if (not isinstance(rejected,list) or len(set(rejected))!=len(rejected)
                or not set(rejected)<=positions.keys() or accepted & set(rejected)
                or any(not isinstance(r,dict) for r in reasons)
                or {r.get('position_id') for r in reasons}!=set(rejected)
                or any(not str(r.get('reason','')).strip() for r in reasons)):
            raise ValueError('拒绝的位置候选缺少明确身份或原图依据。')
        if kind=='category':
            if (anchors or reading.get('categories_complete') is not True
                    or reading.get('omitted_categories') or accepted | set(rejected)!=positions.keys()):
                raise ValueError('类别必须逐项对应完整的位置表，不能仅用两个端点。')
            for i,r in enumerate(observations):
                r['value']=float(i)
            fit=observations
        else:
            if accepted | set(rejected)!=positions.keys():
                raise ValueError('其他位置候选尚未核验或明确拒绝。')
            if len(observations)==2 and len(positions)-len(rejected)>2:
                raise ValueError('存在其他位置候选但未提供未拟合刻度，不能仅凭两点拟合采用。')
            if len(anchors)!=2 or len(set(anchors))!=2 or not set(anchors)<={r['position_id'] for r in observations}:
                raise ValueError('数值轴必须选择两个不同的真实锚点。')
            fit=[r for r in observations if r['position_id'] in anchors]
            if fit[1]['pixel']-fit[0]['pixel']<.5*(observations[-1]['pixel']-observations[0]['pixel']) or fit[0]['value']==fit[1]['value']:
                raise ValueError('数值锚点间距不足或数值相同。')
            direction=reading.get('increases_toward')
            expected=('right' if along==0 else 'bottom') if fit[-1]['value']>fit[0]['value'] else ('left' if along==0 else 'top')
            if direction!=expected:
                raise ValueError('数值增加方向与刻度位置矛盾。')
        group.ticks=[AxisTick(pixel=r['pixel'],value=r['value'],text=r['raw_text'],kind='category' if kind=='category' else 'numeric',
            source='vlm',confidence=.8,image_position=tuple(r['position_analysis'])) for r in fit]
        group.unit=safe_text(reading.get('unit'),180)
        group.label=_axis_title(reading.get('title'),group.unit)
        group.manual_model_type=''
        engine.recalc.refit_axis_group(group,force_type=scale,robust_geometry=False)
        if not validate_axis_group(group)[0]:
            raise ValueError('原公式未建立有效定标。')
        group.review_state=ReviewState.PENDING
        group.calibration_evidence=dict(source='smart_ocr_candidates',observations=observations,
            anchors=list(anchors),axis_type=kind,scale=scale,scale_factor=factor,multiplier_evidence=scale_note,
            increases_toward=reading.get('increases_toward',''),shared_source_id=shared,
            shared_elements=reading.get('shared_elements',[]),axis_line_analysis=line,
            candidate=_plain(candidate),primary=_plain(reading),
            limitations=['仅两个可读刻度，尚无未拟合刻度证据。'] if kind=='numeric' and len(observations)==2 else [])
        project_bound_axis(group)
    result.bbox_analysis=result.plot_bbox_analysis=result.isolation_bbox=common_frame(
        [row['candidates'] for row in rows])
    return result


def common_frame(candidates):
    frames = [item['frame'].get('box_analysis', item['frame']['box']) for item in candidates]
    if any(max(abs(a-b) for a,b in zip(frames[0],frame))>2 for frame in frames[1:]):
        raise ValueError('同一子图的各轴未定位到同一坐标框架。')
    return tuple(frames[0])


def project_bound_axis(group):
    model=axis_model_of(group)
    evidence=group.calibration_evidence
    rows=[]
    along=0 if group.role=='x' else 1
    for index,raw in enumerate(evidence['observations'],1):
        row=deepcopy(raw)
        pixel=float(model.value_to_pixel(row['value']))
        if not math.isfinite(pixel) or abs(pixel-row['pixel'])>row['tolerance']+1e-7:
            raise ValueError('原公式反投影未对齐真实刻度位置。')
        if group.model_type=='category' and round(float(model.pixel_to_value(row['pixel'])))!=int(row['value']):
            raise ValueError('原类别模型无法保持逐项归属。')
        row['id']=('DST:' if evidence['shared_source_id'] else '')+f'R{index}'
        row['position_analysis'][along]=pixel
        row['fit_anchor']=group.model_type=='category' or row['position_id'] in evidence['anchors']
        rows.append(row)
    return rows


def _known_panel_id(value, layout):
    label=str(value or '').strip('()（） ')
    known={row['id'] for row in layout.get('units',[])+layout.get('references',[])}
    if layout.get('unit'):
        known.add(layout['unit']['id'])
    if label in known:
        return label
    matches=[key for key in known if key.casefold()==label.casefold()]
    return matches[0] if len(matches)==1 else label


class SmartReviewIssue(CalibrationIssue):
    """A rejected review with enough identity to inspect its actual evidence."""

    def __init__(self, kind, message, detail):
        super().__init__(kind, message)
        self.detail = dict(detail, kind=kind)


class UnreadableAxis(ValueError):
    """A local reading failed while the frame and axis ownership remain known."""


def _check_visual_axis(candidate, group, raw, result, identity):
    from .model_calibration import _numeric_label

    evidence = group.calibration_evidence
    bound = evidence['candidate']
    panel = bound['panel']
    source = evidence['shared_source_id'] or panel
    layout = candidate.collection.get('smart_layout', {})
    expected = {r['id']: r for r in project_bound_axis(group)}
    valid_text_ids = {t['id'] for t in bound['texts']}

    def reject(kind, message, item=None):
        item = item or {}
        detail = dict(stage='visual_review', panel=panel, panel_id=candidate.panel_id,
                      axis=bound['axis'], axis_id=group.group_id, role=group.role, side=group.side,
                      candidate_digest=identity, passed_axes=list(result['passed_axes']),
                      marker_id=safe_text(item.get('marker_id'), 50), text_id=safe_text(item.get('text_id'), 50),
                      raw_text=safe_text(item.get('raw_text'), 200), reason=safe_text(item.get('reason'), 300))
        raise SmartReviewIssue(kind, f'子图{panel}的{_axis_name(group)}：{message}', detail)

    if not isinstance(raw, dict):
        reject('incomplete_review', '视觉复核没有返回有效的逐轴记录。')
    # A later local rejection must never hide a conflicting panel attribution.
    if (raw.get('receiver_panel') and _known_panel_id(raw['receiver_panel'], layout) != panel
            or raw.get('source_panel') and _known_panel_id(raw['source_panel'], layout) != source):
        reject('axis_ownership', '复核回答指向了其他子图或来源。')
    for field in ('visible_ticks', 'references'):
        items = raw.get(field)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            reject('incomplete_review', '视觉复核缺少原图刻度清单或逐条参考线记录。')
        for item in items:
            for key, owner in (('panel', panel), ('source_panel', source)):
                if (field == 'visible_ticks' or key in item) and _known_panel_id(item.get(key), layout) != owner:
                    reject('axis_ownership', '原图刻度的子图或文字来源归属错误。', item)
    if (raw.get('axis_type') != evidence['axis_type'] or raw.get('scale') != evidence['scale']
            or evidence['axis_type'] == 'numeric' and raw.get('increases_toward') != evidence['increases_toward']):
        reject('axis_type', '视觉复核的轴型、尺度或方向不一致。')
    if (canonical(_axis_title(raw.get('title', ''), raw.get('unit', ''))) != canonical(group.label)
            or canonical(raw.get('unit', '')) != canonical(group.unit)):
        reject('unit_metric', '视觉复核的指标或单位不一致。')
    try:
        factor = float(raw['multiplier'])
    except (KeyError, TypeError, ValueError, OverflowError):
        reject('multiplier', '复读未给出可核验的倍率。')
    if factor != evidence['scale_factor']:
        reject('multiplier', '视觉复核的倍率不一致。')
    note = evidence.get('multiplier_evidence')
    reread = raw.get('multiplier_evidence')
    if note:
        if (not isinstance(reread, dict) or reread.get('text_id') != note['text_id']
                or _multiplier_value(reread.get('raw_text', '')) != note['factor']):
            reject('multiplier', '视觉复核的倍率原文或文字区域不一致。')
    elif reread:
        reject('multiplier', '视觉复核出现未绑定的倍率原文。')
    if evidence['shared_source_id']:
        elements = raw.get('shared_elements')
        if (_known_panel_id(raw.get('source_panel'), layout) != source
                or _known_panel_id(raw.get('receiver_panel'), layout) != panel
                or not isinstance(elements, list) or not all(isinstance(e, str) for e in elements)
                or set(elements) != set(evidence['shared_elements'])):
            reject('sharing', '视觉复核的共享来源或共享内容不一致。')

    for field in ('visible_ticks', 'references'):
        rows = raw.get(field)
        seen = set()
        for item in rows:
            marker = item.get('marker_id')
            if field == 'visible_ticks' and marker == '' and item.get('raw_text'):
                reject('missing_tick', f'参考线漏掉原图可读刻度 {safe_text(item["raw_text"], 200)}。', item)
            if not isinstance(marker, str) or marker not in expected or marker in seen:
                reject('incomplete_review', '复核记录中的参考线编号未知、缺失或重复。', item)
            seen.add(marker)
            original = expected[marker]
            text_id = item.get('text_id')
            if not isinstance(text_id, str) or text_id not in valid_text_ids:
                reject('text_binding', f'{marker} 的文字编号不完整或不在本次原图编号中。', item)
            if text_id != original['text_id']:
                reject('text_binding', f'{marker} 的文字编号 {text_id} 与定标候选所指区域不一致。', item)
            text = item.get('raw_text')
            text_matches = isinstance(text, str) and canonical(text) == canonical(original['raw_text'])
            if evidence['axis_type'] == 'numeric':
                value = _numeric_label(text) if isinstance(text, str) else None
                text_matches = value is not None and value == _numeric_label(original['raw_text'])
            if not text_matches:
                reject('tick_text', f'{marker} 的刻度原文不一致。', item)
            if field == 'references' and item.get('aligned') is not True:
                if item.get('aligned') is False:
                    reject('position_conflict', f'{marker} 与原图刻度的位置有冲突。', item)
                reject('position_uncertain', f'{marker} 与原图刻度是否对齐尚未确定。', item)
        if seen != expected.keys():
            missing = next(key for key in expected if key not in seen)
            reject('incomplete_review', f'复核没有覆盖参考线 {missing}。', dict(marker_id=missing))

    if raw.get('coverage') != 'complete':
        reject('incomplete_review', '原图可读刻度的完整性仍未确定。')
    result['checks'].extend(dict(axis_id=group.group_id, **_plain(row))
                            for row in expected.values() if not row['fit_anchor'])
    result['limitations'].extend(evidence.get('limitations', []))
    if raw.get('evidence_limit'):
        result['limitations'].append(safe_text(raw['evidence_limit'], 500))
    result['passed_axes'].append(dict(axis_id=group.group_id, axis=bound['axis'], panel=panel,
                                      source_panel=source, marker_count=len(expected)))


def check_bound_visual(candidate, response):
    from app.workbench.smart_calibration import calibration_digest
    identity = calibration_digest(candidate)
    if response.get('candidate_digest') != identity:
        raise ValueError('复核没有绑定当前定标候选。')
    axes = response.get('candidate_axes', [])
    if len(axes) != len(candidate.axis_groups) or {r.get('axis_id') for r in axes} != {g.group_id for g in candidate.axis_groups}:
        raise ValueError('视觉复核未覆盖全部轴。')
    result = dict(status='passed', checks=[], limitations=[], passed_axes=[])
    for group in candidate.axis_groups:
        raw = next(r['observation'] for r in axes if r['axis_id'] == group.group_id)
        _check_visual_axis(candidate, group, raw, result, identity)
    return result


def _axis_name(group):
    return ('上X轴' if group.side=='top' else 'X轴') if group.role=='x' else ('右Y轴' if group.side=='right' else '左Y轴')


def _read_images(candidate):
    context=candidate['_context']
    source=candidate.get('source_axis',{})
    overview='page' if source.get('geometry_image_id',source.get('image_id'))=='page' else 'analysis'
    if candidate.get('shared_source_id'):
        source=candidate['source_axis']
        return [_png(source['_raw']),marked_png(source,prefix='SRC:'),_png(candidate['_raw']),
                marked_png(candidate),to_png(context.images[overview])]
    return [_png(candidate['_raw']),marked_png(candidate),to_png(context.images[overview])]


def _detail_text_regions(source, fresh, requested):
    """Recover visible label regions; their ink never supplies tick coordinates."""
    from .calibration_context import _tight_box
    context = source['_context']
    image_id = source['image_id']
    image = context.images[image_id]
    transform = context.transforms[image_id]
    along = 0 if source['role'] == 'x' else 1
    cross = along ^ 1
    height = source['text_height']
    spine = (fresh['axis_line_analysis'][0][cross]-transform.sub_origin[cross])*transform.sub_scale
    outward = 1 if source['side'] in ('bottom','right') else -1
    for position in fresh['positions']:
        coordinate = (position['pixel_analysis']-transform.sub_origin[along])*transform.sub_scale
        if not any(r['bounds'][along]+source['crop'][along] <= coordinate <=
                   r['bounds'][along+2]+source['crop'][along] for r in requested):
            continue
        bounds = [0.,0.,0.,0.]
        bounds[along], bounds[along+2] = coordinate-.8*height, coordinate+.8*height
        bounds[cross], bounds[cross+2] = sorted((spine+outward*.6*height,spine+outward*6*height))
        ink = _tight_box(image.max(2), bounds, source['role'], source['side'])
        if ink is None:
            continue
        world = context.box(image_id, ink)
        def same_region(text):
            box = text['box_analysis']
            overlap = max(0,min(box[2],world[2])-max(box[0],world[0]))*max(0,min(box[3],world[3])-max(box[1],world[1]))
            return overlap > .5*min((box[2]-box[0])*(box[3]-box[1]),(world[2]-world[0])*(world[3]-world[1]))
        if any(same_region(text) for text in fresh['texts']):
            continue
        raw = source['_full'].crop(ink)
        enlarged = raw.resize((raw.width*2,raw.height*2),Image.Resampling.NEAREST)
        padding = max(1,round(height))
        ocr_image = Image.new('RGB',(enlarged.width+2*padding,enlarged.height+2*padding),'white')
        ocr_image.paste(enlarged,(padding,padding))
        words = _ocr(ocr_image)
        box = _local_box(context,fresh['image_id'],world)
        fresh['texts'].append(dict(box_analysis=world,box_image=box,
            box_local=[box[i]-fresh['crop'][i%2] for i in range(4)],
            ocr_draft=' '.join(w['text'] for w in words),
            confidence=min((w['confidence'] for w in words),default=0.),source='local_visible_ink',
            ocr_image_sha256=hashlib.sha256(_png(ocr_image)).hexdigest()))
    fresh['texts'].sort(key=lambda t:(t['box_local'][along]+t['box_local'][along+2],t['box_local'][cross]))
    for index,text in enumerate(fresh['texts'],1):
        text['id'] = f'T{index}'


def _supplement(candidate, regions):
    if not isinstance(regions,list) or not 1<=len(regions)<=4:
        raise ValueError('补读区域不明确，未继续请求。')
    shared=bool(candidate.get('shared_source_id'))
    details=[]
    targets={}
    for region in regions:
        index=region.get('image_index',1)
        if shared and index not in (1,3) or not shared and index!=1:
            raise ValueError('补读必须指向当前轴或声明的来源轴原图。')
        source=candidate['source_axis'] if shared and index==1 else candidate
        box=region.get('bbox_norm',[])
        if (len(box)!=4 or any(not isinstance(v,(int,float)) or not math.isfinite(v) or not 0<=v<=1000 for v in box)
                or box[0]>=box[2] or box[1]>=box[3]):
            raise ValueError('补读区域坐标无效。')
        raw=source['_raw']
        bounds=[math.floor(box[0]*raw.width/1000),math.floor(box[1]*raw.height/1000),
                math.ceil(box[2]*raw.width/1000),math.ceil(box[3]*raw.height/1000)]
        crop=raw.crop(bounds)
        details.append(_png(crop.resize((crop.width*2,crop.height*2),Image.Resampling.NEAREST)))
        targets.setdefault(index,(source,[]))[1].append(dict(region=box,bounds=bounds))
    # Rebuild each affected axis once, retaining enough of its original frame
    # to measure the spine. A text-only strip cannot establish the frame.
    for source,requested in targets.values():
        context=source['_context']
        image_id=source['image_id']
        image=context.images[image_id]
        l,t,r,b=source['frame']['box']
        margin=.15*min(r-l,b-t)
        crop=source['crop']
        bounds=[max(0,math.floor(min(l-margin,crop[0]))),max(0,math.floor(min(t-margin,crop[1]))),
                min(image.shape[1],math.ceil(max(r+margin,crop[2]))),min(image.shape[0],math.ceil(max(b+margin,crop[3])))]
        old=_plain(source)
        key=f'detail_{source["panel"]}_{source["role"]}_{source["side"]}_{source.get("version",1)+1}'
        context.add_scaled_crop(image_id,bounds,key,2)
        fresh=_prepare_axis(context,dict(id=source['panel'],bbox=source['frame']['box_analysis']),
                            AxisGroup(role=source['role'],side=source['side']),image_id=key)
        transform=context.transforms[key]
        # Enlargement helps recover the frame and text, but does not add native
        # pixels. Measure the final short-line bands again on the original ink.
        native=_prepare_axis(context,dict(id=source['panel'],bbox=fresh['frame']['box_analysis']),
                             AxisGroup(role=source['role'],side=source['side']),image_id=image_id)
        if native['frame'].get('geometry_pending') or not native['positions']:
            raise UnreadableAxis('局部补读后仍无可核实的原图位置，未采用放大插值坐标。')
        fresh['positions']=native['positions']
        for position in fresh['positions']:
            position['position_image']=[(position['position_analysis'][i]-transform.sub_origin[i])*transform.sub_scale for i in (0,1)]
        fresh['axis_line_analysis']=native['axis_line_analysis']
        fresh['frame']['box_analysis']=native['frame']['box_analysis']
        fresh['frame']['box']=_local_box(context,key,native['frame']['box_analysis'])
        fresh['geometry_image_id']=image_id
        fresh['geometry_image_sha256']=native['source_image_sha256']
        _detail_text_regions(source,fresh,requested)
        history=list(source.get('supplement_history',[]))
        history.append(dict(previous=old,regions=requested,
                            transform=dict(image_id=key,parent_image_id=image_id,
                                           origin_in_analysis=list(transform.sub_origin),scale=2,
                                           sub_scale=transform.sub_scale)))
        # Replacing the candidate also drops all prior read/review records.
        retained={k:source[k] for k in ('source_axis','shared_source_id','shared_chain','_owner_panel') if k in source}
        version=source.get('version',1)+1
        source.clear(); source.update(fresh)
        source.update(retained,version=version,supplement_history=history)
    if shared:
        source=candidate['source_axis']
        candidate['texts']=[dict(t,id='SRC:'+t['id']) for t in source['texts']]
        candidate['positions']=[dict(p,id='DST:'+p['id'].removeprefix('DST:')) for p in candidate['positions']]
        if 3 not in targets:
            candidate['version']=candidate.get('version',1)+1
            candidate.pop('primary_request',None)
    return details


def _revise_source(candidate, group, reading):
    owner=candidate.get('_owner_panel')
    source_id=str(reading.get('source_panel','')).strip('()（） ')
    if (owner is None or not source_id or source_id==candidate['panel']
            or reading.get('source_axis')!=candidate['axis']
            or str(reading.get('receiver_panel','')).strip('()（） ')!=candidate['panel']
            or not str(reading.get('sharing_basis','')).strip()):
        raise ValueError('共享纠正没有明确的来源、轴角色及原图依据。')
    context=candidate['_context']
    layout=deepcopy(owner.collection['smart_layout'])
    catalog={r['id']:r for r in layout['units']+layout['references']}
    if source_id not in catalog or not any((a['role'],a['side'])==(group.role,group.side) for a in catalog[source_id]['axes']):
        raise ValueError('纠正来源不在本次可核查图群中。')
    elements=reading.get('shared_elements',[])
    if (not isinstance(elements,list) or not set(elements)<={'categories','tick_labels','scale','title','unit'}
            or not set(elements)&{'categories','tick_labels','scale'}
            or 'categories' in elements and set(elements)&{'tick_labels','scale'}):
        raise ValueError('纠正后的共享内容或轴型冲突。')
    # Already published receivers depending on this relation may not be changed.
    published=getattr(context.target,'_smart_published_units',set())
    for prior in published:
        key=prior; visited=set()
        while key in catalog and key not in visited:
            if key==candidate['panel']:
                raise ValueError('共享纠正影响已发布单元，已停止，需人工核对。')
            visited.add(key)
            spec=next((a for a in catalog[key]['axes'] if (a['role'],a['side'])==(group.role,group.side)),{})
            key=spec.get('shared',{}).get('source_id')
    relation=dict(source_id=source_id,role=group.role,side=group.side,elements=list(elements),
                  mode='categories' if 'categories' in elements else ('labels' if 'tick_labels' in elements else 'scale'),
                  basis=safe_text(reading['sharing_basis'],500))
    for row in [layout['unit']]+layout['units']+layout['references']:
        if row['id']==candidate['panel']:
            next(a for a in row['axes'] if (a['role'],a['side'])==(group.role,group.side))['shared']=deepcopy(relation)
    previous=deepcopy(owner.collection['smart_layout'])
    layout['version']=candidate.get('version',1)+1
    owner.collection['smart_layout']=layout
    try:
        rebuilt=build_axis_candidates(owner,group,context)
    except Exception:
        owner.collection['smart_layout']=previous
        raise
    old=_plain(candidate)
    candidate.clear(); candidate.update(rebuilt)
    candidate['source_revision']=dict(previous=old,proposal=deepcopy(reading))
    # Synchronize only this run's unpublished background copies.
    for panel in context.target.panels:
        if panel is owner or not panel.collection.get('smart_calibration_v1') or panel.label in published:
            continue
        other=panel.collection.get('smart_layout',{})
        for row in other.get('units',[])+other.get('references',[]):
            if row['id']==candidate['panel']:
                next(a for a in row['axes'] if (a['role'],a['side'])==(group.role,group.side))['shared']=deepcopy(relation)
        other['version']=max(other.get('version',1),layout['version'])


def _registration_hint(candidate):
    if not candidate.get('registration'):
        return ''
    direction='同列水平坐标' if candidate['role']=='x' else '同行竖向坐标及左右轴归属'
    return ('\n程序提出连续框架配准候选：未测得足够的当前轴短刻线，暂用来源与当前框架的几何对应生成位置。'
            '这只是候选生成方式，不是正确性结论。请独立核对未标注原图中的连续框架、'+direction+
            '和共享尺度；程序P/R线不能当作原图短刻线。若原图确无当地短刻线，须在sharing_basis或evidence_limit如实说明；'
            '不得声称候选线是已观察到的当地刻线。若存在真实短刻线仍以墨迹为准，几何对应证据不足则明确拒绝。\n')


def locate_axis(candidate, group, config, cancelled):
    from .prompt_loader import load_prompt
    from .calibration_client import request_json, trace_snapshot
    def prepare():
        shared=bool(candidate.get('shared_source_id'))
        name='P1S2S-智能定标共享轴.md' if shared else 'P1S2-智能定标控制点.md'
        template,version=load_prompt(name)
        prompt=template.replace('{panel}',candidate['panel']).replace('{axis}',_axis_name(group))
        prompt=prompt.replace('{destination}',candidate['panel']).replace('{source}',candidate.get('shared_source_id',''))
        if not shared:
            texts = '、'.join(t['id'] for t in candidate['texts']) or '空'
            positions = '、'.join(p['id'] for p in candidate['positions']) or '空'
            prompt += f'\n本次文字编号：{texts}。本次位置编号：{positions}。\n'
        prompt+=_registration_hint(candidate)
        return prompt,version
    prompt,version=prepare()
    record=dict(stage='axis_read', panel=candidate['panel'], axis=_axis_name(group), prompt_version=version)
    trace_snapshot('axis_candidates', dict(candidate=_plain(candidate), transforms=candidate['_context'].manifest()))
    reading=request_json(config,prompt,_read_images(candidate),cancelled,record=record)
    binding_misses = _local_text_misses(candidate, reading) if reading.get('status') == 'ok' else []
    if binding_misses:
        record['text_binding_misses'] = binding_misses
    changed=reading.get('status')=='revise_source' or (reading.get('source_panel') and
             str(reading['source_panel']).strip('()（） ')!=candidate.get('shared_source_id'))
    if changed or binding_misses or reading.get('status')=='needs_detail' or reading.get('needs_detail'):
        if cancelled():
            raise ValueError('任务已取消。')
        first=record
        if changed:
            _revise_source(candidate,group,reading)
            extra=[]
        else:
            _supplement(candidate,reading.get('needs_detail') or
                        (_binding_detail_region(candidate,binding_misses) if binding_misses else []))
            extra=[]  # The rebuilt marked/raw images already contain the local enlargement.
        prompt,version=prepare()
        follow=prompt+'\n当前是重建后的新版本原图和T/P候选；旧对应已失效。请重新读图逐项指认，本轴不再追加请求。\n'
        record=dict(stage='axis_rebuilt_read', panel=candidate['panel'], axis=_axis_name(group), prompt_version=version)
        trace_snapshot('axis_rebuilt_candidates', dict(candidate=_plain(candidate), transforms=candidate['_context'].manifest()))
        reading=request_json(config,follow,_read_images(candidate)+extra,cancelled,record=record)
        record['rebuild_request']=first
    if cancelled():
        raise ValueError('任务已取消。')
    if candidate.get('shared_source_id') and str(reading.get('source_panel','')).strip('()（） ')!=candidate['shared_source_id']:
        raise ValueError('共享轴来源与识读结果不一致。')
    if (reading.get('status')!='ok' or reading.get('needs_detail')
            or _local_text_misses(candidate, reading)):
        raise UnreadableAxis(f'子图{candidate["panel"]}的{_axis_name(group)}仍未读清。')
    candidate['primary_request']=record
    candidate['prompt_version']=version
    return reading


def reference_details(candidate, references):
    """Matched original/projected windows; no first-read values are painted."""
    full=candidate['_full']
    context=candidate['_context']
    transform=context.transforms[candidate['image_id']]
    along=0 if candidate['role']=='x' else 1
    original={p['id']:p for p in candidate['positions']}
    pixels=sorted(p['pixel_analysis'] for p in original.values())
    half=.4*min(b-a for a,b in zip(pixels,pixels[1:]))*transform.sub_scale
    across=max(12,round(candidate['text_height']*.8))
    # A shared source's labels belong in the separate source image. On a
    # locally labelled axis the matched windows must keep the printed glyphs.
    local_texts = {} if candidate.get('shared_source_id') else {
        item['id']: _local_box(context, candidate['image_id'], item['box_analysis'])
        for item in candidate['texts']}
    cross = 1 - along
    outside_edge = cross + 2 if candidate['side'] in ('left', 'top') else cross
    padding = max(2, math.ceil(candidate['text_height'] * .15))
    font=ImageFont.truetype('arial.ttf',22)
    panels=[]
    views=[]
    for reference in references:
        position=original[reference['position_id']]['position_analysis']
        x=(position[0]-transform.sub_origin[0])*transform.sub_scale
        y=(position[1]-transform.sub_origin[1])*transform.sub_scale
        bounds=[math.floor(x-(half if along==0 else across)),math.floor(y-(across if along==0 else half)),
                math.ceil(x+(half if along==0 else across)),math.ceil(y+(across if along==0 else half))]
        label_box = local_texts.get(reference.get('text_id'))
        if label_box is not None:
            # At adjoining frames, include nearby glyphs in the same label
            # column/row, so a reader can distinguish the two axis ends.
            centre = (x, y)[along]
            nearby = [box for box in local_texts.values()
                      if abs((box[along] + box[along+2]) / 2 - centre) <= half
                      and abs(box[outside_edge] - label_box[outside_edge]) <= across]
            for box in [label_box, *nearby]:
                for dim in (0, 1):
                    bounds[dim] = min(bounds[dim], math.floor(box[dim]) - padding)
                    bounds[dim+2] = max(bounds[dim+2], math.ceil(box[dim+2]) + padding)
        bounds = [max(0,bounds[0]),max(0,bounds[1]),min(full.width,bounds[2]),min(full.height,bounds[3])]
        raw=full.crop(bounds)
        size=(raw.width*4,raw.height*4)
        enlarged=raw.resize(size,Image.Resampling.NEAREST)
        overlay=enlarged.copy()
        paint=ImageDraw.Draw(overlay)
        coordinate=(reference['position_analysis'][along]-transform.sub_origin[along])*transform.sub_scale-bounds[along]
        # One or two display pixels can represent integer and half-pixel
        # centres without moving the native projection or original ink.
        doubled_coordinate=round((coordinate*4+1.5)*2)
        for raster_coordinate in range(doubled_coordinate//2,(doubled_coordinate+1)//2+1):
            paint.line((raster_coordinate,0,raster_coordinate,overlay.height-1) if along==0 else
                       (0,raster_coordinate,overlay.width-1,raster_coordinate),fill='#ad0060',width=1)
        panel=Image.new('RGB',(size[0]*2+20,size[1]+34),'white')
        panel.paste(enlarged,(0,34))
        panel.paste(overlay,(size[0]+20,34))
        label=ImageDraw.Draw(panel)
        titles=['Original - '+reference['id'],'Reference - '+reference['id']]
        text_width=max(label.textlength(title,font=font) for title in titles)
        label_font=font if text_width<=size[0]-6 else ImageFont.truetype('arial.ttf',max(8,math.floor(22*(size[0]-6)/text_width)))
        label.text((3,3),titles[0],fill='black',font=label_font)
        label.text((size[0]+23,3),titles[1],fill='#ad0060',font=label_font)
        panels.append(panel)
        views.append(dict(reference_id=reference['id'],bounds_image=bounds,display_scale=4))
    width=max(p.width for p in panels)
    height=sum(p.height for p in panels)+8*(len(panels)-1)
    columns=1 if height<=6*width else min(3,len(panels))
    rows=[panels[i:i+columns] for i in range(0,len(panels),columns)]
    sheet=Image.new('RGB',(width*columns+8*(columns-1),sum(max(p.height for p in row) for row in rows)+8*(len(rows)-1)),'white')
    y=0
    for row_index,row in enumerate(rows):
        for column,panel in enumerate(row):
            x=column*(width+8)
            sheet.paste(panel,(x,y))
            views[row_index*columns+column]['panel_origin']=[x,y]
        y+=max(p.height for p in row)+8
    from .calibration_client import trace_snapshot
    trace_snapshot('reference_detail_layout',dict(image_id=candidate['image_id'],header_height=34,panels=views))
    return _png(sheet)


def registration_projection(candidate, references):
    """Connect receiver projections to source ink through the recorded frame map."""
    source=candidate['source_axis']
    if candidate['image_id']!=source['image_id']:
        raise ValueError('共享几何复核缺少同一原图坐标系。')
    registration=candidate['registration']
    transform=candidate['_context'].transforms[candidate['image_id']]
    boxes=[candidate['frame']['box'],source['frame']['box'],candidate['crop'],source['crop']]
    bounds=[max(0,math.floor(min(b[i] for b in boxes))) for i in (0,1)]
    bounds += [min(candidate['_full'].size[i],math.ceil(max(b[i+2] for b in boxes))) for i in (0,1)]
    raw=candidate['_full'].crop(bounds)
    display_scale=2
    overlay=raw.resize((raw.width*display_scale,raw.height*display_scale),Image.Resampling.NEAREST)
    paint=ImageDraw.Draw(overlay)
    font=ImageFont.truetype('arial.ttf',24)
    along=0 if candidate['role']=='x' else 1
    cross=along^1
    source_cross=(source['axis_line_analysis'][0][cross]-transform.sub_origin[cross])*transform.sub_scale
    target_cross=(candidate['axis_line_analysis'][0][cross]-transform.sub_origin[cross])*transform.sub_scale
    direction=1 if source_cross>target_cross else -1
    padding=.4*max(candidate['text_height'],source['text_height'])
    def display(point):
        return tuple(round((point[i]-bounds[i])*display_scale+(display_scale-1)/2) for i in (0,1))
    for reference in references:
        target_along=(reference['position_analysis'][along]-transform.sub_origin[along])*transform.sub_scale
        source_along=(target_along-registration['offset'])/registration['scale']
        start=[0.,0.]; end=[0.,0.]
        start[along],start[cross]=target_along,target_cross-direction*padding
        end[along],end[cross]=source_along,source_cross+direction*padding
        # Original source pixels are never used as projection coordinates.
        target=list(start); target[cross]=target_cross
        origin=list(end); origin[cross]=source_cross
        paint.line([display(p) for p in (start,target,origin,end)],fill='#ad0060',width=1)
        label=display(start)
        paint.text((label[0]+5,label[1]-28),reference['id'],fill='#ad0060',font=font)
    return _png(overlay),dict(image_id=candidate['image_id'],bounds_image=bounds,
                             display_scale=display_scale,registration=dict(registration))


def text_region_sheet(candidate, *, prefix=''):
    """Show original glyphs with IDs in separate headers, away from axis ink."""
    font = ImageFont.truetype('arial.ttf',22)
    panels = []
    for text in candidate['texts']:
        box = text['box_image']
        raw = candidate['_full'].crop([math.floor(box[0]),math.floor(box[1]),math.ceil(box[2]),math.ceil(box[3])])
        scale = min(2.,300/max(1,raw.width))
        size = (max(1,round(raw.width*scale)),max(1,round(raw.height*scale)))
        panel = Image.new('RGB',(320,size[1]+42),'white')
        panel.paste(raw.resize(size,Image.Resampling.NEAREST),(10,36))
        ImageDraw.Draw(panel).text((10,3),prefix+text['id'],fill='#754000',font=font)
        panels.append(panel)
    rows = [panels[i:i+2] for i in range(0,len(panels),2)]
    sheet = Image.new('RGB',(650,sum(max(p.height for p in row)+10 for row in rows)),'white')
    y = 0
    for row in rows:
        for column,panel in enumerate(row):
            sheet.paste(panel,(column*330,y))
        y += max(p.height for p in row)+10
    return _png(sheet)


def review_bound_unit(candidate, context, config, verify_config, cancelled, axes, *, originals=None):
    from .prompt_loader import load_prompt
    from .calibration_client import request_json, trace_snapshot
    from app.workbench.smart_calibration import calibration_digest, smart_state
    identity=calibration_digest(candidate)
    def current_candidates():
        return {row['axis_id']:_plain(row['candidates']) for row in axes}
    held = smart_state(candidate).get('retained_axes', {})
    groups = [g for g in candidate.axis_groups if g.group_id not in held]
    bound={g.group_id:g.calibration_evidence['candidate'] for g in groups}
    if current_candidates()!=bound:
        raise ValueError('候选在拟合后发生变化，旧复核已失效。')
    observations=[]
    records=[]
    report = dict(status='passed', checks=[], limitations=[], passed_axes=[])
    def request_evidence(record, image_roles):
        return dict(trace_dir=record.get('trace_dir', ''), prompt_sha256=record.get('prompt_sha256', ''),
                    image_sha256=list(record.get('image_sha256', [])), image_roles=image_roles)
    template,version=load_prompt('P1S3-智能定标反投影复核.md')
    rejected = {}
    for group in groups:
        if cancelled():
            raise ValueError('任务已取消。')
        evidence=next(row['candidates'] for row in axes if row['axis_id']==group.group_id)
        references=project_bound_axis(group)
        shared=bool(evidence.get('shared_source_id'))
        source=evidence.get('source_axis',{})
        overview='page' if source.get('geometry_image_id',source.get('image_id'))=='page' else 'analysis'
        if shared:
            source=evidence['source_axis']
            registered=bool(evidence.get('registration'))
            if registered:
                detail,view_transform=registration_projection(evidence,references)
                trace_snapshot('registration_review_image',view_transform)
            else:
                detail=reference_details(evidence,references)
            images=[_png(source['_raw']),text_region_sheet(source,prefix='SRC:'),
                    _png(evidence['_raw']),detail,to_png(context.images[overview])]
            explanation=(f'图1是来源({source["panel"]}){_axis_name(group)}原图，图2是来源文字区域原图裁片，完整SRC:T编号在裁片上方，不覆盖文字。'
                f'图3为当前({evidence["panel"]}){_axis_name(group)}原图，'+
                ('图4为来源与当前轴处在同一原图中的完整框架，DST:R从当前反投影位置经候选框架配准逆变换延伸到来源轴。'
                 '请用图5未标注原图核对连续框架，并逐条核对R与来源真实短刻线及数值原文；数据点、曲线、Aa等显著性字母不能作为刻度。'
                 '程序连线和配准仍是待核验假设，不能因画出了连接就接受；'
                 if registered else
                 '图4按DST:R编号成对展示放大区域，同一编号左侧Original是原图，右侧Reference在相同窗口增加待核对参考线；')+
                '图5是完整未标注科研图。')
        else:
            images=[_png(evidence['_raw']),text_region_sheet(evidence),
                    reference_details(evidence,references),to_png(context.images[overview])]
            explanation=(f'图1是当前({evidence["panel"]}){_axis_name(group)}原图；图2是文字区域原图裁片，'
                '完整T编号在各裁片上方，不覆盖文字；图3按R编号成对展示放大对照：'
                '左侧Original是未改原始刻线，右侧Reference在完全相同窗口增加待核对参考线。'
                '图4是完整未标注科研图，用于判断轴/子图归属与标题。')
        prompt=template.replace('{panel}',evidence['panel']).replace('{axis}',_axis_name(group)).replace('{images}',explanation)
        prompt += '\n图2实际文字区域编号：' + '、'.join(t['id'] for t in evidence['texts']) + '。仅依据原图选择编号。\n'
        if shared:
            prompt+='\ntext_id须逐字使用图2的完整编号（例如SRC:T1），不能只写SRC:T；若编号或原文读不清请明确拒绝，不能猜编号。\n'
            prompt+='\n当前轴存在短刻线时，应以短刻线中心为位置依据。落在同一柱组内、对应同一类别名称、或标记顺序正确，均不能证明参考线与短刻线对齐。'+('请逐条核对同框图中的原始墨迹与参考线；' if registered else '请比较同一编号的Original与Reference；')+'不预设存在错线，也不预设所有线都正确。共享字段shared_elements必须是字符串数组。\n'
            prompt+=_registration_hint(evidence)
        else:
            prompt+='\n当前轴存在短刻线时，以短刻线中心核对位置；柱组中心或文字框中心不能代替刻线。比较同一编号的Original与Reference，不预设存在错线或全部正确。text_id须逐字使用图2的完整编号（如T1），不能只写T；读不清或无对应文字区域时明确拒绝，不绑定相邻子图文字。\n'
        record=dict(stage='visual_review', panel=candidate.label, axis=_axis_name(group), prompt_version=version)
        trace_snapshot('review_candidates', dict(candidate=_plain(evidence), transforms=context.manifest(), fitted_axis=group.to_dict()))
        image_roles = (['source_original', 'source_text', 'current_original', 'reference', 'overview']
                       if shared else ['current_original', 'current_text', 'reference', 'overview'])
        try:
            raw=request_json(config,prompt,images,cancelled,record=record)
        except ValueError as exc:
            detail = dict(panel=candidate.label, panel_id=candidate.panel_id, axis=evidence['axis'],
                          axis_id=group.group_id, role=group.role, side=group.side, stage='visual_review',
                          candidate_digest=identity, passed_axes=list(report['passed_axes']),
                          **request_evidence(record, image_roles))
            raise SmartReviewIssue('review_request', str(exc), detail) from exc
        if cancelled():
            raise ValueError('任务已取消。')
        if calibration_digest(candidate)!=identity or current_candidates()!=bound:
            raise ValueError('视觉复核期间候选发生变化。')
        try:
            _check_visual_axis(candidate, group, raw, report, identity)
        except SmartReviewIssue as exc:
            exc.detail.update(request_evidence(record, image_roles))
            local = {'axis_type', 'unit_metric', 'multiplier', 'missing_tick', 'text_binding',
                     'tick_text', 'position_conflict', 'position_uncertain', 'incomplete_review'}
            if originals is None or shared or exc.kind not in local:
                raise
            rejected[group.group_id] = exc
            continue
        observations.append(dict(axis_id=group.group_id,observation=raw))
        records.append(record)
    if rejected:
        if not report['passed_axes']:
            raise next(iter(rejected.values()))
        # Bind the final audit to the exact mix of retained and reviewed axes.
        # Never publish a projection or a text verdict for a rejected axis.
        state = smart_state(candidate)
        for index, group in enumerate(candidate.axis_groups):
            if group.group_id in rejected:
                state.setdefault('retained_axes', {})[group.group_id] = safe_text(rejected[group.group_id])
                candidate.axis_groups[index] = deepcopy(originals[group.group_id])
        groups = [g for g in groups if g.group_id not in rejected]
        identity = calibration_digest(candidate)
    audit=None
    if verify_config and verify_config.get('enabled'):
        text_template,text_version=load_prompt('P1S4-智能定标文字审核.md')
        packet=dict(candidate_digest=identity,axes=[g.to_dict() for g in groups],
                    visual=report,observations=observations,shared=candidate.collection['smart_layout'],
                    independence='视觉首读和复核来自同一Flash；本次审核只读文字，不构成独立验图。')
        if smart_state(candidate).get('retained_axes'):
            packet['retained_axes'] = smart_state(candidate)['retained_axes']
        prompt=text_template.replace('{evidence}',json.dumps(packet,ensure_ascii=False).replace('<','\\u003c'))
        record=dict(stage='text_review', panel=candidate.label, prompt_version=text_version)
        detail = dict(panel=candidate.label, panel_id=candidate.panel_id, stage='text_review',
                      candidate_digest=identity, passed_axes=list(report['passed_axes']))
        try:
            answer=request_json(verify_config,prompt,[],cancelled,record=record)
        except ValueError as exc:
            detail.update(request_evidence(record, []))
            raise SmartReviewIssue('text_review_request', str(exc), detail) from exc
        names={'axis_ownership','sharing','axis_type','scale_once','unit_metric','evidence_limits'}
        fields=answer.get('fields',{})
        if (answer.get('candidate_digest')!=identity or not isinstance(fields,dict) or set(fields)!=names
                or any(not isinstance(v,dict) or v.get('status')!='consistent' or not str(v.get('reason','')).strip() for v in fields.values())):
            detail.update(request_evidence(record, []))
            raise SmartReviewIssue('text_review', '文字证据审核未通过，未采用定标。', detail)
        audit=dict(answer=answer,record=record,prompt_version=text_version,visual_review=False)
    if cancelled() or calibration_digest(candidate)!=identity or current_candidates()!=bound:
        raise ValueError('任务或定标版本已失效，未采用结果。')
    return dict(visual=report,visual_requests=records,text=audit,prompt_version=version,
                independence='same_model_visual_reread_not_independent_vision',candidate_digest=identity)
