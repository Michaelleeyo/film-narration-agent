"""Original-scene sync relative to the adopted source, not a lip-reading model."""
from runtime_support import run as bounded_run
import json, math, subprocess
from pathlib import Path
from fractions import Fraction
import numpy as np
from editorial_tools import load,digest
from original_sound_gate import union_seconds,subtract_intervals

RATE=8000

def pcm(path,start,duration,stream=None):
    if start<0:raise ValueError('PCM检查起点不能为负')
    args=['ffmpeg','-nostdin','-v','error','-ss',f'{start:.6f}','-i',str(path),'-t',f'{duration:.6f}','-map','0:'+str(stream if stream is not None else 'a:0'),'-vn','-ar',str(RATE),'-ac','2','-c:a','pcm_f32le','-f','f32le','-']
    result=bounded_run(args,capture_output=True)
    if result.returncode:raise ValueError('无法解码同期音频：'+result.stderr.decode('utf-8',errors='replace')[-300:])
    data=np.frombuffer(result.stdout,dtype='<f4')
    return data[:len(data)//2*2].reshape(-1,2).astype(np.float64)

def waveform_offset(reference,search,pad_seconds,tolerance_seconds):
    n=len(reference);pad=round(pad_seconds*RATE)
    if n<400 or len(search)<n+2*pad-16:return dict(status='pending_review',reason='有效采样长度不足，不能确认偏移')
    n=min(n,len(search)-2*pad);reference=reference[:n];search=search[:n+2*pad]
    candidates=[]
    for ch in range(2):
        x=reference[:,ch];x=x-x.mean();energy=float(np.mean(x*x))
        if energy<1e-10:continue
        y=search[:,ch];size=1<<(len(y)+n-2).bit_length()
        corr=np.fft.irfft(np.fft.rfft(y,size)*np.fft.rfft(x[::-1],size),size)[n-1:len(y)]
        sums=np.concatenate(([0.],np.cumsum(y)));squares=np.concatenate(([0.],np.cumsum(y*y)))
        var=np.maximum(squares[n:]-squares[:-n]-(sums[n:]-sums[:-n])**2/n,1e-20)
        score=np.abs(corr)/np.sqrt(np.sum(x*x)*var);at=int(np.argmax(score));best=float(score[at])
        mask=np.abs(np.arange(len(score))-at)>max(1,round(tolerance_seconds*RATE))
        alternative=float(np.max(score[mask])) if np.any(mask) else 0
        candidates.append(dict(channel=ch,similarity=min(1,best),offset_seconds=(at-pad)/RATE,alternative_peak=alternative,reference_rms=math.sqrt(energy)))
    if not candidates:return dict(status='pending_review',reason='原声窗口近静音，波形不能提供同步依据')
    best=max(candidates,key=lambda x:x['similarity'])
    if best['similarity']<.75:return dict(status='needs_work',reason='成片原声与采用片源波形不匹配',**best)
    if best['similarity']-best['alternative_peak']<.025:return dict(status='pending_review',reason='波形周期性或重复过强，存在多个可能偏移',**best)
    return dict(status='pass',**best)

def frame(path,when,width,height):
    vf=f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,crop=trunc(iw*0.7/2)*2:trunc(ih*0.6/2)*2:trunc(iw*0.15/2)*2:trunc(ih*0.15/2)*2,scale=64:64,format=gray'
    result=bounded_run(['ffmpeg','-nostdin','-v','error','-ss',f'{when:.6f}','-i',str(path),'-frames:v','1','-vf',vf,'-f','rawvideo','-'],capture_output=True)
    if result.returncode or len(result.stdout)!=4096:raise ValueError('同期画面抽帧失败')
    return np.frombuffer(result.stdout,dtype=np.uint8).astype(float)/255

def timestamped_frames(path,start,duration,width,height):
    """Return decoded images and their actual source PTS, without FPS resampling."""
    import re
    vf=f'scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,crop=trunc(iw*0.7/2)*2:trunc(ih*0.6/2)*2:trunc(iw*0.15/2)*2:trunc(ih*0.15/2)*2,scale=64:64,format=gray,showinfo'
    args=['ffmpeg','-nostdin','-hide_banner','-v','info','-ss',str(start),'-i',str(path),'-map','0:v:0','-an','-vf',vf,'-fps_mode','passthrough']
    args+=['-t',str(duration)] if duration is not None else ['-frames:v','1']
    result=bounded_run(args+['-f','rawvideo','-'],capture_output=True)
    if result.returncode:raise ValueError('带PTS同期抽帧失败')
    n=len(result.stdout)//4096;trace=result.stderr.decode('utf-8',errors='replace')
    times=[start+float(x) for x in re.findall(r'\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:([-\d.e+]+)',trace)][:n]
    if not n or len(times)!=n:raise ValueError('同期抽帧与PTS数量不一致')
    return np.frombuffer(result.stdout[:n*4096],dtype=np.uint8).reshape(n,4096).astype(float)/255,times


def picture_offset(source,export,source_time,timeline_time,width,height,tolerance,pad=.3):
    target,export_pts=timestamped_frames(export,timeline_time,None,width,height)
    candidates,source_pts=timestamped_frames(source,source_time-pad,pad*2,width,height)
    expected=source_time+export_pts[0]-timeline_time
    errors=np.mean((candidates-target[0])**2,axis=1);best=float(np.min(errors))
    equivalent=np.where(errors<=best+max(1e-7,best*.05))[0]
    chosen=min(equivalent,key=lambda i:abs(source_pts[i]-expected));offset=source_pts[chosen]-expected
    ambiguous=len(equivalent)>1 and max(source_pts[i] for i in equivalent)-min(source_pts[i] for i in equivalent)>tolerance*2
    status='pending_review' if ambiguous or best>.01 else 'needs_work' if abs(offset)>tolerance else 'pass'
    return dict(status=status,offset_seconds=offset,mean_square_error=best,actual_export_pts=export_pts[0],matched_source_pts=source_pts[chosen],expected_source_pts=expected,note='以实际解码帧PTS校准，避免任意秒取帧与FPS重采样引入一至两帧测量偏差')


def audio_origin(track,root):
    ref=track.get('source_reference')
    if ref:
        if track.get('sha256')!=digest(root/track['file']):raise ValueError('缓存音频身份不符')
        return (root/ref['file']).resolve(),float(ref['source_in'])+float(track.get('in',0)),ref.get('stream_index'),True
    return (root/track['file']).resolve(),float(track.get('in',0)),track.get('stream_index'),False

def video_origin(shot,root):
    ref=shot.get('source_reference',{})
    return (root/ref.get('file',shot['source'])).resolve(),float(ref.get('source_in',0))+float(shot['in'])-float(shot.get('origin',0))

def audit(spec,root,final=False):
    policy=spec['sync_policy']
    if policy.get('enabled') is not True:raise ValueError('原声音画同步检查不能关闭')
    events=load(root/spec['original_sound_policy']['events']);events=[x for x in events if x['kind']=='original']
    shots=load(root/spec['edl']);plan=load(root/spec['sound_policy']['plan']);issues=[];segments=[];review=[]
    fps=float(Fraction(spec.get('fps','24000/1001')));tolerance=1/fps+.002;pad=float(policy.get('search_seconds',.3))
    if not .1<=pad<=1:raise ValueError('偏移搜索范围应在0.1–1秒，不能放宽同步容差')
    source_default=spec.get('source');expected_stream=spec.get('source_audio_index')
    for ev in events:
        a=float(ev['at']);d=float(ev['duration']);b=a+d;source=(root/ev.get('source',source_default)).resolve();source_in=float(ev['source_in']);source_out=float(ev['source_out']);row=dict(id=ev['id'],timeline=[a,b],source=str(source),source_range=[source_in,source_out],windows=[])
        def fail(code,detail):issues.append(dict(code=code,location=ev['id'],next_action=detail))
        if abs(source_out-source_in-d)>.002:fail('original_duration_mismatch','原声源区间与成片时长不一致，不能拉伸')
        selected=[t for t in plan['tracks'] if t.get('role')=='original' and t.get('original_id')==ev['id']]
        if len(selected)!=1:fail('original_audio_track_identity','每个原声事件必须对应一条明确original_id的实际原声轨');segments.append(row);continue
        track=selected[0];path=(root/track['file']).resolve();origin,start,stream,cached=audio_origin(track,root)
        if expected_stream is None or stream!=expected_stream:fail('original_audio_stream_mismatch','核对采用音轨绝对索引，不能混入修复版或配音版')
        if origin!=source or abs(start-source_in)>.002:fail('original_audio_source_mismatch','原声轨的采用片源或源入点与画面事件不一致')
        if abs(float(track.get('at',0))-a)>.002 or abs(float(track['duration'])-d)>.002 or track.get('speed',1)!=1:fail('original_audio_timeline_mismatch','修正实际原声入点、时长或变速，不能只修改登记表')
        selected_shots=[]
        for shot in shots:
            sa=float(shot['at']);sd=float(shot['out'])-float(shot['in']);left=max(a,sa);right=min(b,sa+sd)
            # Adjacent decimal cuts can overlap by floating-point roundoff only.
            if right-left<=1e-7:continue
            selected_shots.append([left,right]);vsource,vstart=video_origin(shot,root)
            expected=source_in+left-a;actual=vstart+left-sa
            if vsource!=source or abs(actual-expected)>tolerance or shot.get('speed',1)!=1:fail('original_video_source_mismatch','原声期间视频源、源切点或变速与同期声音不一致；有意分轨不能自动冒充同期')
        if union_seconds(subtract_intervals([[a,b]],selected_shots))>.002:fail('original_video_gap','原声时间段没有完整连续画面覆盖')
        if not source.is_file() or not path.is_file():fail('original_source_missing','补齐同版片源和实际原声素材');segments.append(row);continue
        if any(x['location']==ev['id'] for x in issues):segments.append(row);continue
        if d>=6:
            length=min(5,d/3);starts=[.2,(d-length)/2,d-length-.2]
        else:length=max(.05,d-.4);starts=[max(0,(d-length)/2)]
        offsets=[]
        for offset in starts:
            expected=pcm(source,source_in+offset,length,expected_stream)
            sample=dict(source_time=source_in+offset,timeline_time=a+offset,duration=length)
            if cached:
                actual=pcm(path,float(track.get('in',0))+offset,length,track.get('stream_index'))
                # Direct origin alignment is evaluated with surrounding decoded samples, not a handwritten reference.
                # Search the available symmetric cache margin at both edges.
                # Direct correlation at zero lag misclassifies sub-millisecond
                # decoder/resampler phase differences as a different recording.
                before=min(pad,float(track.get('in',0))+offset,max(0,float(track['duration'])-offset-length))
                if before<1/RATE:
                    # At a cache edge, exact normalized waveform similarity still verifies same content.
                    n=min(len(actual),len(expected));x=expected[:n,0]-expected[:n,0].mean();y=actual[:n,0]-actual[:n,0].mean();den=float(np.linalg.norm(x)*np.linalg.norm(y));score=float(abs(np.dot(x,y))/den) if den>1e-12 else None
                    sample['cache_identity']=dict(status='pass' if score is not None and score>=.75 else 'pending_review' if score is None else 'needs_work',similarity=score)
                else:
                    cache_window=pcm(path,float(track.get('in',0))+offset-before,length+2*before,track.get('stream_index'));sample['cache_identity']=waveform_offset(expected,cache_window,before,tolerance)
                c=sample['cache_identity']
                if c['status']=='needs_work' or (c.get('offset_seconds') is not None and abs(c['offset_seconds'])>.002):fail('original_cache_mismatch','缓存波形与源片声明不符，重新定位缓存，不能仅填写source_reference')
                elif c['status']=='pending_review':review.append(dict(id=ev['id'],timeline=[a+offset,a+offset+length],reason='缓存近静音或波形不唯一，来源确认受限'))
            if final:
                actual=pcm(root/spec['output_video'],a+offset-pad,length+2*pad)
                match=waveform_offset(expected,actual,pad,tolerance);sample['export_audio']=match
                if match['status']=='needs_work':fail('original_export_audio_mismatch',match['reason'])
                elif match['status']=='pending_review':review.append(dict(id=ev['id'],timeline=[a+offset,a+offset+length],reason=match['reason']))
                else:
                    offsets.append(match['offset_seconds'])
                    if abs(match['offset_seconds'])>tolerance:fail('original_export_offset',f"实测声音偏移{match['offset_seconds']*1000:.1f}毫秒，超出一帧容差，需局部修复")
                width,height=spec.get('size',[960,540])
                timing=picture_offset(source,root/spec['output_video'],source_in+offset+length/2,a+offset+length/2,width,height,tolerance)
                sample['export_picture_timing']=timing
                if timing['status']=='needs_work':fail('original_export_picture_offset','实测画面偏移超出一帧容差，修复片段PTS与拼接')
                elif timing['status']=='pending_review':review.append(dict(id=ev['id'],timeline=[a+offset,a+offset+length],reason='画面静态/重复或比对差异，需连续观看确认'))
                reference_frame=frame(source,source_in+offset+length/2,width,height);export_frame=frame(root/spec['output_video'],a+offset+length/2,width,height);difference=float(np.mean(np.abs(reference_frame-export_frame)));sample['frame_mean_absolute_difference']=difference
                if difference>.18:fail('original_export_picture_mismatch','原声段成片画面与源片同期抽帧明显不一致，检查错误缓存、镜头或帧率')
                elif difference>.10:review.append(dict(id=ev['id'],timeline=[a+offset,a+offset+length],reason='同期画面抽帧差异较大，需实际审看；不以静态图推断口型'))
            row['windows'].append(sample)
        if len(offsets)>1 and max(offsets)-min(offsets)>tolerance:fail('original_export_drift','原声前中后实测偏移变化超过一帧，检查帧率或时间拉伸')
        segments.append(row)
    return dict(result='needs_work' if issues else 'pending_review' if review else 'pass',issues=issues,segments=segments,review_required=review,scope='相对于采用片源的独立原声，不含有意分轨的低电平旁白承托',tolerance_seconds=tolerance,actual_listening='pending',limits=['不识别演员口型，也不证明源片本身不存在配音错位','近静音、周期波形和静态画面无法单独证明同步，必须列待审','抽帧一致不能替代连续观看'])
