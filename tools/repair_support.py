"""Repairs produce standard inputs; normal pipeline gates remain mandatory."""
import copy
import uuid
from pathlib import Path
from production_tools import load, save

ROOT=Path(__file__).resolve().parents[1]

def fresh(path,data):
    path=Path(path).resolve()
    if path.exists():raise ValueError('输出已存在，另存新版本：'+str(path))
    save(path,data)

def revision(spec,output,label):
    result=copy.deepcopy(spec);video=Path(spec['output_video'])
    result['output_video']=str(video.with_name(video.stem+'-'+label+'.mp4'))
    result['output_srt']=str(Path(result['output_video']).with_suffix('.srt'))
    for k in ('output_video','output_srt'):
        if (ROOT/result[k]).exists():raise ValueError('目标交付已存在，使用新output名称')
    if spec.get('delivery'):
        delivery=load(ROOT/spec['delivery'])
        def remap(v):
            if isinstance(v,dict):
                out={k:remap(x) for k,x in v.items()}
                if v.get('path') and out.get('path')!=v['path']:
                    out.pop('sha256',None);out['version']=label
                return out
            if isinstance(v,list):return [remap(x) for x in v]
            if isinstance(v,str):
                for key in ('output_video','output_srt'):
                    try:
                        if (ROOT/v).resolve()==(ROOT/spec[key]).resolve():return result[key]
                    except OSError:pass
            return v
        delivery=remap(delivery)
        # Waivers are tied to the old file hash and revision. They must be
        # re-evaluated on the new output before being adopted again.
        if delivery.get('waivers'):
            delivery['previous_waivers_pending_review']=delivery.pop('waivers')
        if result.get('delivery_target'):
            delivery['delivery_target']=result['delivery_target']
            delivery['delivery_kind']=result['delivery_kind']
            delivery.pop('render_receipt',None)
        delivery['size']=result.get('size',delivery.get('size'))
        delivery['delivery_id']=str(delivery.get('delivery_id','delivery'))+'-'+label
        path=Path(output).resolve().with_name(Path(output).stem+'-delivery.json')
        fresh(path,delivery);result['delivery']=str(path)
    result['repair_note']='请使用本地流水线运行本配置；复核受影响材料并重新绑定新交付，不沿用旧验收结论'
    return result

def upscale(pipeline,output,dry_run=False):
    spec=load(pipeline);old=spec.get('size',[960,540]);spec['size']=[1920,1080];spec['delivery_kind']='final'
    if spec.get('badge'):
        spec['badge']['width']=round(spec['badge']['width']*1920/old[0])
        spec['badge']['margin']=round(spec['badge'].get('margin',36)*1920/old[0])
    if dry_run:return spec
    if Path(output).exists():raise ValueError('输出已存在')
    from delivery_target import lock
    if spec.get('workflow_policy'):
        spec['workflow_policy']['feedback_checks']=1
    spec['delivery_target']=lock(Path(output).with_suffix('.target.json'),'final',[1920,1080],'正式成片升规格指令及栏目1080p标准',spec.get('source'))
    result=revision(spec,output,Path(output).stem);fresh(output,result);return result

def reseal(pipeline,output,segment=None,segment_id=None):
    spec=load(pipeline);shots=load(ROOT/spec['edl'])
    if segment_id is not None:
        matches=[i+1 for i,s in enumerate(shots) if s.get('id')==segment_id]
        if len(matches)!=1:raise ValueError('segment-id须唯一对应EDL镜头id')
        segment=matches[0]
    if segment is None or not 1<=segment<=len(shots):raise ValueError('镜头序号越界')
    if Path(output).exists():raise ValueError('输出已存在')
    spec.setdefault('render_revisions',{})[str(segment)]=uuid.uuid4().hex
    result=revision(spec,output,Path(output).stem);fresh(output,result);return result

def audio_offset(pipeline,output,offset,track_id):
    import math
    spec=load(pipeline);plan=load(ROOT/spec['sound_policy']['plan'])
    if not math.isfinite(offset):raise ValueError('偏移必须为有限数')
    tracks=[x for x in plan['tracks'] if x.get('id')==track_id]
    if len(tracks)!=1:raise ValueError('track-id须唯一对应混音轨，不能整体移动镜头代替修音频')
    track=tracks[0];at=float(track.get('at',0))+offset
    if at<0 or at+track['duration']>plan['duration']+.001:raise ValueError('修正后音轨越界，不自动截断对白')
    track['at']=at
    plan['repair']=dict(kind='audio_offset',track_id=track_id,offset_seconds=offset,
                       note='正数延后音轨；重新混音、归一化并更新同版计划与凭据，再运行同期检查')
    fresh(output,plan);return plan
