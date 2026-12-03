"""Evidence-first context for explicit calibration; never used by normal extraction."""
from copy import deepcopy
import hashlib
import json
from math import isfinite
import re

import cv2
import numpy as np

from app.workbench.models import CropTransform, ExtractionTarget, Panel
from .axis_evidence import AxisEvidence, _frames, safe_text


class CalibrationIssue(ValueError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def _id(prefix, values):
    return prefix + hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:12]


def _line(frame, role, side):
    x1,y1,x2,y2 = frame
    return [[x1,y1 if side=='top' else y2],[x2,y1 if side=='top' else y2]] if role=='x' else (
        [[x2 if side=='right' else x1,y1],[x2 if side=='right' else x1,y2]])


def _tight_box(gray, bounds, role, side):
    """Locate visible glyphs, without claiming to recognize their text."""
    h,w=gray.shape
    x1,y1,x2,y2=map(int,(max(0,bounds[0]),max(0,bounds[1]),min(w,bounds[2]),min(h,bounds[3])))
    if x2<=x1 or y2<=y1:return None
    mask=(gray[y1:y2,x1:x2]<180).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(mask)
    glyphs=[s for s in stats[1:] if s[4]>=3 and s[3]>=3 and s[2]<6*s[3]
            and s[3]<8*s[2] and s[3]<.9*(y2-y1)]
    if not glyphs:return None
    # In a Y strip the nearest word is the tick, not a distant rotated axis title.
    if role=='y':
        edge=max(s[0]+s[2] for s in glyphs) if side=='left' else min(s[0] for s in glyphs)
        height=float(np.median([s[3] for s in glyphs]))
        glyphs=[s for s in glyphs if (edge-(s[0]+s[2]) if side=='left' else s[0]-edge)<4*height]
    box=[x1+min(s[0] for s in glyphs)-1,y1+min(s[1] for s in glyphs)-1,
         x1+max(s[0]+s[2] for s in glyphs)+1,y1+max(s[1]+s[3] for s in glyphs)+1]
    return [int(max(0,box[0])),int(max(0,box[1])),int(min(w,box[2])),int(min(h,box[3]))]


class SmartImageContext:
    """Images with explicit transforms; no OCR candidate is needed to ask the VLM."""

    def __init__(self, target, engine):
        self.target = target
        self.engine = engine
        self.images = {'analysis': engine.get_analysis_image(target)}
        transform = target.transform or CropTransform(target.page_no, target.bbox_pt, target.analysis_dpi)
        self.transforms = {'analysis': CropTransform(target.page_no, target.bbox_pt, target.analysis_dpi)}
        document = engine.document
        if document is not None:
            page = document._doc[target.page_no - 1]
            self.images['page'] = document.render_page(target.page_no, target.analysis_dpi)
            self.transforms['page'] = CropTransform(target.page_no, target.bbox_pt, target.analysis_dpi,
                                                    sub_origin=transform.page_to_analysis(page.rect.x0, page.rect.y0))

    def manifest(self):
        return [dict(image_id=key, width=image.shape[1], height=image.shape[0],
                     origin_in_analysis=list(self.transforms[key].sub_origin),
                     scale=self.transforms[key].sub_scale)
                for key, image in self.images.items()]

    def point(self, image_id, position):
        if image_id not in self.images or len(position) != 2:
            raise ValueError('模型坐标缺少有效的图像编号或二维位置。')
        x, y = map(float, position)
        height, width = self.images[image_id].shape[:2]
        if not (isfinite(x) and isfinite(y) and 0 <= x <= width and 0 <= y <= height):
            raise ValueError('模型位置超出所声明的原图。')
        return self.transforms[image_id].to_analysis(x, y)

    def box(self, image_id, bounds):
        if len(bounds) != 4:
            raise ValueError('模型区域必须有四个坐标。')
        a, b = self.point(image_id, bounds[:2]), self.point(image_id, bounds[2:])
        if a[0] >= b[0] or a[1] >= b[1]:
            raise ValueError('模型区域为空或方向颠倒。')
        return [*a, *b]

    def pngs(self, keys=None):
        from .propose import to_png
        return [to_png(self.images[key]) for key in (keys if keys is not None else self.images)]

    def add_crop(self, image_id, bounds, key):
        self.box(image_id, bounds)
        image = self.images[image_id]
        left, top = int(bounds[0]), int(bounds[1])
        right, bottom = int(np.ceil(bounds[2])), int(np.ceil(bounds[3]))
        parent = self.transforms[image_id]
        self.images[key] = image[top:bottom, left:right].copy()
        self.transforms[key] = CropTransform(self.target.page_no, self.target.bbox_pt,
            self.target.analysis_dpi, sub_origin=parent.to_analysis(left, top), sub_scale=parent.sub_scale)
        return key

    def visible_box(self, image_id, bounds):
        mapped = self.box(image_id, bounds)
        image = self.images[image_id]
        x1, y1, x2, y2 = bounds
        crop = image[int(y1):int(np.ceil(y2)), int(x1):int(np.ceil(x2))]
        if not crop.size or not np.any(crop < 180):
            raise ValueError('文字证据区域为空，不能确认刻度、单位或倍率。')
        return mapped

    def add_scaled_crop(self, image_id, bounds, key, scale=2):
        """Record pixel-centre mapping for a locally enlarged evidence image."""
        self.add_crop(image_id, bounds, key)
        image = self.images[key]
        parent = self.transforms[key]
        self.images[key] = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        correction = .5 / scale - .5
        self.transforms[key] = CropTransform(self.target.page_no, self.target.bbox_pt,
            self.target.analysis_dpi, sub_origin=parent.to_analysis(correction, correction),
            sub_scale=parent.sub_scale * scale)
        return key

    def add_detail(self, bounds):
        image = self.images['analysis']
        x1, y1, x2, y2 = bounds
        left, top = max(0, int(x1)), max(0, int(y1))
        right, bottom = min(image.shape[1], int(np.ceil(x2))), min(image.shape[0], int(np.ceil(y2)))
        if right > left and bottom > top:
            self.images['detail'] = image[top:bottom, left:right].copy()
            self.transforms['detail'] = CropTransform(self.target.page_no, self.target.bbox_pt,
                                                     self.target.analysis_dpi, sub_origin=(left, top))


class CalibrationContext:
    def __init__(self, target, panel, group, engine, *, image=None):
        self.target,self.panel,self.group=target,panel,group
        self.image=engine.get_analysis_image(target) if image is None else image
        self.evidence=AxisEvidence(target,panel,self.image,engine.document)
        if self.evidence.scope_error():raise CalibrationIssue('scope',self.evidence.scope_error())
        if len([g for g in panel.axis_groups if g.role=='x'])>1:
            raise CalibrationIssue('scope','当前子图有多根 X，尚无独立数据绑定；请明确保留需要使用的 X 轴。旧定标保留。')
        self.sources=[];self.candidates=[];self._source_images={};self._source_maps={}
        self.frame=self.evidence.frames[0] if len(self.evidence.frames)==1 else None
        from .calibration_layout import reading_bounds
        self.reading_bbox=reading_bounds(self.frame or panel.bbox_analysis,
            _frames(self.evidence.segments,(0,0,self.image.shape[1],self.image.shape[0])),
            (self.image.shape[1],self.image.shape[0]))
        self.line=_line(self.frame,group.role,group.side) if self.frame else self._partial_line()
        self.positions=self.evidence._short_lines(group,self.line) if self.line else []
        self.native_words=self._words(engine)
        self._add_source('local',self.line,self.positions,self.image,self.evidence,None)
        all_frames=_frames(self.evidence.segments,(0,0,self.image.shape[1],self.image.shape[0]))
        if self.line:
            for frame in all_frames:
                if self.frame and np.allclose(frame,self.frame,atol=2):continue
                self._add_shared(frame,self.evidence,self.image,None)
        # Missing shared text outside the original selection: read the same page,
        # preserving an explicit source->analysis transform. Never change the panel.
        if self.line and not any(c['source_id']!='local' for c in self.candidates) and len(self.candidates)<len(self.positions):
            document=engine.document
            if document is not None and getattr(document,'_doc',None) is not None:
                page=document._doc[target.page_no-1]
                page_image=document.render_page(target.page_no,target.analysis_dpi)
                full_target=ExtractionTarget(page_no=target.page_no,bbox_pt=tuple(page.rect),analysis_dpi=target.analysis_dpi)
                full_panel=Panel(bbox_analysis=(0,0,page_image.shape[1],page_image.shape[0]))
                full=AxisEvidence(full_target,full_panel,page_image,document)
                tr=target.transform or CropTransform(target.page_no,target.bbox_pt,target.analysis_dpi)
                origin=tr.page_to_analysis(page.rect.x0,page.rect.y0)
                for frame in full.frames:self._add_shared(frame,full,page_image,origin)

    def _partial_line(self):
        g=self.group;along,cross=(0,1) if g.role=='x' else (1,0)
        box=self.panel.bbox_analysis;span=box[along+2]-box[along]
        side=box[cross+2] if g.side in ('bottom','right') else box[cross]
        lines=[s for s in self.evidence.segments if abs(s[cross+2]-s[cross])<max(2,.004*span)
               and s[along+2]-s[along]>.5*span and abs(s[cross]-side)<.25*(box[cross+2]-box[cross])
               and box[along]<=s[along]<s[along+2]<=box[along+2]]
        if not lines:return None
        chosen=min(lines,key=lambda s:abs(s[cross]-side))
        return [list(chosen[:2]),list(chosen[2:])]

    def _words(self,engine):
        pdf=getattr(engine.document,'_doc',None)
        if pdf is None:return []
        page=pdf[self.target.page_no-1]
        tr=self.target.transform or CropTransform(self.target.page_no,self.target.bbox_pt,self.target.analysis_dpi)
        import pymupdf
        result=[]
        for w in page.get_text('words'):
            if not w[4].strip() or '\ufffd' in w[4]:continue
            r=pymupdf.Rect(w[:4])*page.rotation_matrix
            a=tr.page_to_analysis(r.x0,r.y0);b=tr.page_to_analysis(r.x1,r.y1)
            result.append(dict(text=w[4],bbox=[*a,*b]))
        return result

    def _add_shared(self,frame,evidence,image,origin):
        g=self.group;along=0 if g.role=='x' else 1
        if g.role!='x':return
        line=_line(frame,g.role,g.side)
        mapped=[[p[0]+(origin[0] if origin else 0),p[1]+(origin[1] if origin else 0)] for p in line]
        span=abs(self.line[1][along]-self.line[0][along])
        # Alignment is a candidate relation only, not permission to borrow a scale.
        if any(abs(mapped[i][along]-self.line[i][along])>.015*span for i in (0,1)):return
        if abs(mapped[0][1-along]-self.line[0][1-along])<.03*span:return
        positions=evidence._short_lines(g,line)
        mapped_positions=[p+(origin[along] if origin else 0) for p in positions]
        if not self.positions or len(positions)!=len(self.positions):return
        if any(abs(a-b)>.015*span for a,b in zip(mapped_positions,self.positions)):return
        sid=_id('source-',dict(frame=list(frame),origin=origin,role=g.role,side=g.side))
        self._add_source(sid,line,positions,image,evidence,origin)

    def _add_source(self,sid,line,positions,image,evidence,origin):
        if sid!='local' and not positions:return
        g=self.group;along,cross=(0,1) if g.role=='x' else (1,0)
        pairs=[];rows=[]
        if line:
            span=abs(line[1][along]-line[0][along]);axis=line[0][cross]
            gaps=np.diff(positions);gap=float(np.median(gaps)) if len(gaps) else span/4
            for i,p in enumerate(positions):
                near=min(([p-positions[i-1]] if i else [])+([positions[i+1]-p] if i+1<len(positions) else []) or [gap])
                half=.46*near
                start=axis+max(3,.012*span) if g.side in ('bottom','right') else axis-.24*span
                end=axis+.11*span if g.side in ('bottom','right') else axis-max(3,.012*span)
                bounds=[p-half,start,p+half,end] if g.role=='x' else [start,p-half,end,p+half]
                if sid=='local':
                    box=self.reading_bbox
                    bounds=[max(bounds[0],box[0]),max(bounds[1],box[1]),min(bounds[2],box[2]),min(bounds[3],box[3])]
                label=_tight_box(evidence.gray,bounds,g.role,g.side)
                receiver=p if sid=='local' else self.positions[i]
                pairs.append(dict(receiver_pixel=receiver,source_pixel=p+(origin[along] if origin else 0)))
                if label is None:continue
                position=[receiver,self.line[0][1]] if g.role=='x' else [self.line[0][0],receiver]
                hint=''
                if origin is None:
                    words=[w for w in self.native_words if label[0]<=sum(w['bbox'][::2])/2<=label[2]
                           and label[1]<=sum(w['bbox'][1::2])/2<=label[3]]
                    hint=' '.join(w['text'] for w in sorted(words,key=lambda w:w['bbox'][0]))
                rows.append(dict(id=_id('tick-',[sid,round(receiver,4)]),source_id=sid,pixel=receiver,
                    tick_position=position,label_bbox=label,text_hint=hint,position_source=evidence.source))
        # Text-only PDFs can provide controls without a drawn spine. Image-only
        # missing controls may still be proposed by the model and locally checked.
        if sid=='local' and not rows and not positions:
            box=self.panel.bbox_analysis;span=box[along+2]-box[along]
            edge=box[cross+2] if g.side in ('bottom','right') else box[cross]
            for word in self.native_words:
                b=word['bbox'];mid=[(b[0]+b[2])/2,(b[1]+b[3])/2]
                if not all(box[k]<=mid[k]<=box[k+2] for k in (0,1)):continue
                if abs(mid[cross]-edge)>.22*(box[cross+2]-box[cross]):continue
                if _tight_box(self.evidence.gray,b,g.role,g.side) is None:continue
                rows.append(dict(id=_id('text-',b),source_id='local',pixel=mid[along],tick_position=mid,
                    label_bbox=b,text_hint=word['text'],position_source='pdf_text'))
        if sid!='local' and not rows:return
        source=dict(id=sid,kind='local' if sid=='local' else 'shared',role=g.role,side=g.side,
                    axis_line=line,pairs=pairs,confirmed=False,
                    origin_in_analysis=list(origin or (0,0)),image_size=[image.shape[1],image.shape[0]])
        overrides=self.panel.collection.get('calibration_source_overrides',{})
        source['confirmed']=sid!='local' and overrides.get(g.group_id)==sid
        self.sources.append(source);self.candidates.extend(rows)
        self._source_images[sid]=image;self._source_maps[sid]=source

    def describe(self):
        from .model_calibration import _protected
        return dict(axis_id=self.group.group_id,role=self.group.role,side=self.group.side,
            panel_bbox=list(self.panel.bbox_analysis),axis_line=self.line,receiver_pixels=self.positions,
            reading_bbox=list(self.reading_bbox),
            manual_axis_type=self.group.manual_model_type,
            manual_ticks=[t.to_dict() for t in self.group.ticks if _protected(t,self.group)],
            sources=deepcopy(self.sources),candidates=deepcopy(self.candidates),
            coordinate_space='target_analysis',image_size=[self.image.shape[1],self.image.shape[0]])

    def images(self,focused=False):
        x1,y1,x2,y2=self.panel.bbox_analysis
        crop=self.image[max(0,int(y1)):int(np.ceil(y2)),max(0,int(x1)):int(np.ceil(x2))]
        canvas=self.image.copy()
        for c in self.candidates:
            x,y=map(round,c['tick_position'])
            cv2.circle(canvas,(x,y),4,(0,0,255),1)
            cv2.putText(canvas,c['id'],(x+5,y-6),cv2.FONT_HERSHEY_SIMPLEX,.35,(0,0,255),1)
        images=[crop,self.image,canvas]
        self.image_manifest=[dict(image_id='current',origin_in_analysis=[int(x1),int(y1)],scale=1,rotation=0),
            dict(image_id='context',origin_in_analysis=[0,0],scale=1,rotation=0),
            dict(image_id='positions',origin_in_analysis=[0,0],scale=1,rotation=0)]
        if focused or any(s['origin_in_analysis']!=[0,0] for s in self.sources):
            # One contact sheet per source preserves every candidate, not a first-N cutoff.
            for source in self.sources:
                rows=[c for c in self.candidates if c['source_id']==source['id']]
                if not rows:continue
                if source['origin_in_analysis']!=[0,0]:
                    images.append(self._source_images[source['id']])
                    self.image_manifest.append(dict(image_id='source-page-'+source['id'],source_id=source['id'],
                        origin_in_analysis=source['origin_in_analysis'],scale=1,rotation=0))
                sheet=np.full((len(rows)*72,520,3),255,np.uint8)
                for i,c in enumerate(rows):
                    b=list(map(int,c['label_bbox']));img=self._source_images[source['id']][b[1]:b[3],b[0]:b[2]]
                    if img.size:
                        scale=min(2.,270/img.shape[1],52/img.shape[0])
                        enlarged=cv2.resize(img,None,fx=scale,fy=scale)
                        sheet[i*72+16:i*72+16+enlarged.shape[0],240:240+enlarged.shape[1]]=enlarged
                    cv2.putText(sheet,c['id'],(5,i*72+30),cv2.FONT_HERSHEY_SIMPLEX,.45,(0,0,0),1)
                images.append(sheet)
                self.image_manifest.append(dict(image_id='labels-'+source['id'],source_id=source['id'],
                    coordinate_space='candidate_contact_sheet',position_coordinates='use_candidate_id',
                    label_regions=[dict(candidate_id=c['id'],source_bbox=c['label_bbox']) for c in rows]))
        for info,img in zip(self.image_manifest,images):info['size']=[img.shape[1],img.shape[0]]
        return images

    def resolve(self,data):
        from .model_calibration import _numeric_label
        g=self.group
        if not isinstance(data,dict) or (data.get('axis_id'),data.get('role'),data.get('side'))!=(g.group_id,g.role,g.side):
            raise CalibrationIssue('scope','模型未明确当前轴归属，旧定标保留。')
        if data.get('conflict'):raise CalibrationIssue('conflict','与人工或可见刻度冲突：'+safe_text(data['conflict']))
        if data.get('scope_ambiguous') or data.get('source_ambiguous'):
            raise CalibrationIssue('source','共享来源或范围不明确；请指定参考来源或补充当前轴刻度。')
        kind=data.get('axis_type')
        if kind not in ('linear','log10','ln','datetime','category'):
            raise CalibrationIssue('type','坐标类型未明确，请在当前轴选择类型。')
        if g.manual_model_type and kind!=g.manual_model_type:
            raise CalibrationIssue('conflict','模型类型与人工轴类型冲突，旧定标保留。')
        scale=self._scale(data,kind)
        candidates={c['id']:c for c in self.candidates};rows=[];used=set();sources=set()
        raw=data.get('ticks') if isinstance(data.get('ticks'),list) else []
        for row in raw:
            if not isinstance(row,dict):continue
            if row.get('status')=='conflict':raise CalibrationIssue('conflict','存在相互矛盾的刻度，请核对原文。')
            text=str(row.get('text') or '').strip()
            if row.get('status')=='unreadable' or not text or text=='UNREADABLE':continue
            cid=row.get('candidate_id');c=candidates.get(cid)
            if c is None:
                c=self._proposed(row,data)
                cid=c['id']
            if cid in used:raise CalibrationIssue('position','刻度候选重复，旧定标保留。')
            used.add(cid);sources.add(c['source_id'])
            if c['source_id']!='local':
                src=self._source_maps[c['source_id']]
                if src['origin_in_analysis']!=[0,0] and not src['confirmed']:
                    raise CalibrationIssue('source','来源位于原选图之外，图组关系需人工确认；请通过“更多操作 → 指定共享来源”核对。')
                selected=self.panel.collection.get('calibration_source_overrides',{}).get(g.group_id)
                if selected and selected!=src['id']:
                    raise CalibrationIssue('source','模型返回的来源与您指定的来源不一致，旧定标保留。')
                if not selected and len([s for s in self.sources if s['kind']=='shared'])>1:
                    raise CalibrationIssue('source','有多个共享来源，请在当前轴“更多操作 → 指定共享来源”中选择。')
                if not src['confirmed'] and (data.get('source_id')!=src['id'] or data.get('shared_relation') is not True):
                    raise CalibrationIssue('source','共享关系未确认；请在当前轴选择参考来源。')
                # Category identity + aligned receivers can be read from the figure.
                # Numerical scales need local matching controls or an explicit human reference.
                if kind!='category' and not src['confirmed']:
                    raise CalibrationIssue('source','共享数值尺度缺少本图控制点，请明确选择参考来源。')
            rows.append(dict(text=text,axis_pixel=c['pixel'],tick_position=list(c['tick_position']),
                label_bbox=list(c['label_bbox']),candidate_id=cid,source_id=c['source_id']))
        if len(rows)<2:raise CalibrationIssue('unreadable','未读出足够的可靠刻度；请补读标签或添加缺少的控制点。')
        rows.sort(key=lambda r:r['axis_pixel'])
        pixels=[r['axis_pixel'] for r in rows]
        if len(set(pixels))!=len(pixels):raise CalibrationIssue('position','刻度位置重复，不能提交。')
        if len(sources)>1:raise CalibrationIssue('source','同一轴混用了不同标签来源，请选择唯一来源。')
        if kind=='category':
            expected=[c for c in self.candidates if c['source_id'] in sources]
            if not set(c['id'] for c in expected).issubset(used):
                raise CalibrationIssue('unreadable','类别尚未完整对应，请补读未确定的类别。')
            if self.positions and any(not any(abs(p-q)<1 for q in pixels) for p in self.positions):
                raise CalibrationIssue('unreadable','当前图仍有未对应类别的位置，请补读缺少的类别。')
            if not expected and data.get('complete') is not True:
                raise CalibrationIssue('unreadable','新发现的类别范围尚未确认完整，旧定标保留。')
            if len(set(r['text'] for r in rows))!=len(rows):
                raise CalibrationIssue('type','同名不同位置的类别需离散映射支持，本轮保留原定标。')
            gaps=np.diff(pixels)
            if len(gaps)>1 and np.ptp(gaps)>.1*np.median(gaps):
                raise CalibrationIssue('type','类别不等距，不能套用当前连续类别模型；旧定标保留。')
        else:
            numbers=[_numeric_label(r['text']) for r in rows]
            if kind!='datetime' and any(v is None or not isfinite(v) for v in numbers):
                raise CalibrationIssue('unreadable','有数值刻度无法解析，请核对原文字及倍率。')
            if len(rows)==2 and not g.manual_model_type:
                raise CalibrationIssue('type','仅两个控制点无法独立确定尺度类型，请在当前轴明确选择线性、对数或日期。')
            # Native, visible numeric labels are contrary evidence, not disposable outliers.
            for c in self.candidates:
                value=_numeric_label(c.get('text_hint',''))
                if c['source_id'] in sources and value is not None and c['id'] not in used:
                    raise CalibrationIssue('conflict','仍有原文数值刻度未核对，不能遗漏后凑拟合。')
        return dict(axis_id=g.group_id,role=g.role,side=g.side,axis_type=kind,complete=True,
            ticks=rows,axis_line=self.line,coordinate_space='analysis_evidence',
            _validated_context=self.evidence,scale_factor=scale,
            context_record=dict(sources=[deepcopy(s) for s in self.sources if s['id'] in sources],
                controls=deepcopy(rows),receiver_pixels=list(self.positions),scale_note=data.get('scale_note',''),scale_factor=scale))

    def _scale(self,data,kind):
        """Normalize a printed common power of ten, never a model supplied value."""
        if not data.get('scale_note'):return 1.
        from .model_calibration import _numeric_label
        note=str(data['scale_note']).strip().replace(' ', '')
        value=_numeric_label(re.sub(r'^[×x*]', '', note))
        try:
            b=list(map(float,data['scale_bbox']))
            if data.get('coordinate_space')=='axis_crop':
                ox,oy=map(int,self.panel.bbox_analysis[:2]);b=[b[0]+ox,b[1]+oy,b[2]+ox,b[3]+oy]
            elif data.get('coordinate_space')!='target_analysis':raise ValueError()
            box=self.reading_bbox
            if kind in ('category','datetime') or value is None or not isfinite(value) or value<=0:raise ValueError()
            if not re.match(r'^[×x*]?10(?:\^|[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻])',note):raise ValueError()
            if len(b)!=4 or not all(isfinite(v) for v in b):raise ValueError()
            if not all(box[k]<=b[k]<b[k+2]<=box[k+2] for k in (0,1)):raise ValueError()
            if _tight_box(self.evidence.gray,b,self.group.role,self.group.side) is None:raise ValueError()
            return value
        except (ValueError,TypeError,KeyError):
            raise CalibrationIssue('type','整体倍率缺少可核对的本图原文位置，旧定标保留；请补充完整刻度值。') from None

    def _proposed(self,row,data):
        """Models may discover missing local controls; require real text at their location."""
        g=self.group;along,cross=(0,1) if g.role=='x' else (1,0)
        try:
            p=list(map(float,row['tick_position']));b=list(map(float,row['label_bbox']))
            if data.get('coordinate_space')=='axis_crop':
                ox,oy=map(int,self.panel.bbox_analysis[:2]);p=[p[0]+ox,p[1]+oy];b=[b[0]+ox,b[1]+oy,b[2]+ox,b[3]+oy]
            elif data.get('coordinate_space')!='target_analysis':raise ValueError()
            box=self.panel.bbox_analysis
            if len(p)!=2 or len(b)!=4 or not all(isfinite(v) for v in p+b):raise ValueError()
            if not all(box[k]<=p[k]<=box[k+2] and self.reading_bbox[k]<=b[k]<b[k+2]<=self.reading_bbox[k+2] for k in (0,1)):raise ValueError()
            tight=_tight_box(self.evidence.gray,b,g.role,g.side)
            if tight is None or not b[along]<=p[along]<=b[along+2]:raise ValueError()
            span=box[along+2]-box[along]
            if self.line:
                if abs(p[cross]-self.line[0][cross])>max(2,.015*span):raise ValueError()
                outward=1 if g.side in ('bottom','right') else -1
                if ((b[cross] if outward>0 else b[cross+2])-self.line[0][cross])*outward<-.005*span:raise ValueError()
            else:
                edge=box[cross+2] if g.side in ('bottom','right') else box[cross]
                if abs((b[cross]+b[cross+2])/2-edge)>.25*(box[cross+2]-box[cross]):raise ValueError()
                # A text-only control needs a centered, unrotated glyph row.
                if abs(p[along]-(b[along]+b[along+2])/2)>.025*span:raise ValueError()
            if self.positions:
                near=[v for v in self.positions if abs(v-p[along])<.02*span]
                if len(near)!=1:raise ValueError()
                p[along]=near[0]
            else:
                # No short tick: use the visible, unrotated word anchor itself.
                # A model coordinate merely somewhere inside its box is insufficient.
                x1,y1,x2,y2=map(int,tight)
                mask=(self.evidence.gray[y1:y2,x1:x2]<180).astype(np.uint8)
                _,_,stats,_=cv2.connectedComponentsWithStats(mask)
                glyphs=[s for s in stats[1:] if s[4]>=3 and s[3]>=3]
                if not glyphs:raise ValueError()
                height=float(np.median([s[3] for s in glyphs]))
                centers=[s[1]+s[3]/2 for s in glyphs]
                if max(centers)-min(centers)>.35*height or y2-y1>2*height:raise ValueError()
                anchor=(tight[along]+tight[along+2])/2
                if abs(p[along]-anchor)>max(1,.12*height):raise ValueError()
                p[along]=anchor
            return dict(id=_id('proposed-',p+b),pixel=p[along],tick_position=p,label_bbox=b,source_id='local')
        except (KeyError,TypeError,ValueError,IndexError):
            raise CalibrationIssue('position','新增刻度缺少可核对的本图文字或位置，请在当前轴补充控制点。') from None
