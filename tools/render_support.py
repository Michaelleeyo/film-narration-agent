"""Local render helpers: frame-bound packaging and measured machine profiles."""
from runtime_support import run as bounded_run
import hashlib,json,re,subprocess,time
from fractions import Fraction
from pathlib import Path

def stamp(seconds):
    value=max(0,round(seconds*1000));h,value=divmod(value,3600000);m,value=divmod(value,60000);s,ms=divmod(value,1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'

def local_cues(text,start,end,aligned_fps=None):
    """Intersect global cues with exact frame boundaries, including cross-cut cues."""
    def seconds(value):
        h,m,s=value.replace(',','.').split(':');return int(h)*3600+int(m)*60+float(s)
    result=[]
    for block in re.split(r'\n\s*\n',text.replace('\r','').strip()):
        lines=block.splitlines();index=next((i for i,x in enumerate(lines) if '-->' in x),None)
        if index is None:continue
        match=re.fullmatch(r'\s*(\d+:\d+:\d+[,.]\d+)\s*-->\s*(\d+:\d+:\d+[,.]\d+)\s*',lines[index])
        if not match:raise ValueError('不支持的SRT时间行，使用整片包装或规范化字幕')
        a,b=map(seconds,match.groups())
        if aligned_fps:
            # libass stores dialogue times in centiseconds. Quantize the local
            # burn copy toward the preceding tick so the target frame sees it.
            rate=Fraction(str(aligned_fps))
            offset=round(start*rate)
            first=max(offset,round(a*rate))
            stop=min(round(end*rate),round(b*rate))
            if stop<=first:continue
            ticks=[(frame-offset)*100//rate for frame in (first,stop)]
            if any(tick*rate <= (frame-offset-1)*100 for tick,frame in zip(ticks,(first,stop))):
                raise ValueError('该输出帧无法用烧录器的百分之一秒精度表示')
            a,b=(tick/100 for tick in ticks)
        elif a<end and b>start:
            a,b=max(a,start)-start,min(b,end)-start
        else:
            continue
        result.append(f'{len(result)+1}\n{stamp(a)} --> {stamp(b)}\n'+ '\n'.join(lines[index+1:]))
    return '\n\n'.join(result)+'\n' if result else ''

def packaging(spec,shot,fps,duration,folder,rooted,digest):
    """Return local subtitle content and local badge visibility; no audio dependencies."""
    rate=float(Fraction(fps));start=round(shot['at']*rate)/rate
    finish=round((shot['at']+shot['out']-shot['in'])*rate)/rate
    aligned_fps=fps if spec.get('subtitle_policy',{}).get('frame_alignment') else None
    cues=local_cues(rooted(spec['subtitle']).read_text(encoding='utf-8-sig'),start,finish,aligned_fps) if spec.get('burn_subtitles') else ''
    badge=spec.get('badge');local_badge=None
    if badge:
        width,height=spec.get('size',[960,540]);bw=int(badge['width']);margin=int(badge.get('margin',36))
        if bw<=0 or margin<0 or bw+2*margin>width:raise ValueError('角标尺寸或边距不适合当前画幅')
        hide=[]
        for a,b in badge.get('hide',[]):
            if a<0 or b<=a or b>duration+.05:raise ValueError('角标隐藏区间无效')
            if a<finish and b>start:hide.append([max(a,start)-start,min(b,finish)-start])
        local_badge=dict(file=str(rooted(badge['file'])),sha256=digest(rooted(badge['file'])),width=bw,margin=margin,hide=hide)
    style=None
    if spec.get('burn_subtitles') and (spec.get('delivery_kind')=='final' or spec.get('subtitle_policy',{}).get('font_file')):
        from qc_subtitles import style as burn_style
        style=burn_style(spec,rooted('.'))
    return dict(recipe='packaged-v2',cues=cues,badge=local_badge,style=style)

def packaged_filter(base,package,folder):
    inputs=[];filters=[f'[0:v]{base}[base]'];current='base'
    badge=package['badge']
    if badge:
        inputs=['-i',badge['file']];filters.append(f"[1:v]scale={badge['width']}:-1[badge]")
        hide='+'.join(f'between(t,{a},{b})' for a,b in badge['hide']);enable=f'not({hide})' if hide else '1'
        filters.append(f"[{current}][badge]overlay=W-w-{badge['margin']}:{badge['margin']}:enable='{enable}'[branded]");current='branded'
    if package['cues'] and package.get('style'):
        from qc_subtitles import cues,filter_for
        burn=filter_for(cues(package['cues']),package['style'],folder)
        filters.append(f'[{current}]{burn}[subbed]');current='subbed'
    elif package['cues']:
        key=hashlib.sha256(package['cues'].encode()).hexdigest()[:24];path=(folder/(key+'.srt')).resolve()
        if not path.exists():path.write_text(package['cues'],encoding='utf-8')
        escaped=str(path).replace('\\','/').replace(':',r'\:').replace("'",r"\'")
        filters.append(f"[{current}]subtitles=filename='{escaped}'[subbed]");current='subbed'
    return inputs,['-filter_complex',';'.join(filters),'-map',f'[{current}]']

def environment():
    def output(args):return bounded_run(args,capture_output=True,text=True,encoding='utf-8',errors='replace',check=True).stdout.strip()
    return dict(gpu=output(['nvidia-smi','--query-gpu=name,driver_version','--format=csv,noheader']),ffmpeg=output(['ffmpeg','-version']).splitlines()[0])

def record_decision(folder,strategy,encoding,workers,profile,profile_path):
    values=dict(strategy=strategy,encoding=encoding,workers=workers,profile_environment=profile.get('environment') if profile else None)
    key=hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()[:16]
    path=Path(folder)/'决策记录.md';previous=path.read_text(encoding='utf-8') if path.exists() else '# 决策记录\n'
    if f'渲染选择 {key}' in previous:return
    baseline=next((x for x in profile.get('rows',[]) if x['preset']=='p5' and x['backend']=='cpu'),None) if profile else None
    reason=f'采用环境匹配的客观校准档案 {profile_path}；基准耗时 {baseline["seconds"]:.3f} 秒，候选按SSIM筛选后比较耗时' if baseline else '无有效校准档案或不适用样片校准，沿用明确编码配置与默认并发'
    text=f'''\n## 渲染选择 {key}

- 问题与必须满足的约束：降低编码和返工耗时，保留字幕、角标、帧时轴及既有验收门。
- 可行选项：分段包装或legacy整片包装；NVENC p3/p4/p5；CPU或CUDA解码缩放；单任务或双任务。显式配置优先。
- 推荐项与实际采用项：{json.dumps(values,ensure_ascii=False)}。
- 未采用原因与依据：{reason}；未入选候选不满足保守筛选线或实测更慢，具体见校准档案。显式指定项依本次配置执行。
- 影响范围：本次新导出及受影响缓存；不重制已有交付。
- 执行结果：渲染命令完成，分项耗时及路径见渲染耗时.json、渲染路径.json；后续终检和听看状态单列。
'''
    path.write_text(previous+text,encoding='utf-8')

def load_profile(path):
    if not Path(path).is_file():return None
    profile=json.loads(Path(path).read_text(encoding='utf-8'))
    return profile if profile.get('environment')==environment() and profile.get('qualified') else None

def ensure_profile(path,source,start,folder):
    """Calibrate once per environment; a failed calibration keeps established NVENC defaults."""
    profile=load_profile(path)
    if profile:return profile
    env=environment();folder=Path(folder)/'calibration';folder.mkdir(parents=True,exist_ok=True)
    key=hashlib.sha256(json.dumps(env,sort_keys=True).encode()).hexdigest()[:24]
    attempt=folder/(key+'.json')
    if attempt.exists():return None
    sample=folder/(key+'.mkv')
    try:
        bounded_run(['ffmpeg','-v','error','-nostdin','-y','-ss',str(start),'-i',str(source),'-t','12','-map','0:v:0','-an','-c:v','copy',str(sample)],capture_output=True,check=True)
        profile=benchmark(sample,folder/key,8)
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(profile,ensure_ascii=False,indent=2),encoding='utf-8');return profile
    except (ValueError,RuntimeError,OSError,subprocess.CalledProcessError):
        attempt.write_text(json.dumps(dict(environment=env,status='calibration_unavailable',action='retain p5/NVENC and existing worker defaults'),ensure_ascii=False,indent=2),encoding='utf-8')
        return None

def accelerated_filter(source,width,height,fps,probe):
    video=next(s for s in probe(source)['streams'] if s.get('codec_type')=='video')
    if video.get('pix_fmt') not in ('yuv420p','nv12') or video.get('sample_aspect_ratio','1:1') not in ('1:1','N/A') or video.get('side_data_list'):
        raise ValueError('CUDA缩放仅采用已验证的8位方像素无旋转片源')
    ratio=min(width/video['width'],height/video['height']);w=max(2,int(video['width']*ratio)//2*2);h=max(2,int(video['height']*ratio)//2*2)
    return f'scale_cuda={w}:{h},hwdownload,format=nv12,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,setpts=PTS-STARTPTS,fps={fps},setpts=N/(({fps})*TB)'

def benchmark(source,folder,seconds=8):
    """Benchmark only; never silently change a production encoding configuration."""
    import film,film_checks as qa
    from concurrent.futures import ThreadPoolExecutor
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);source=Path(source).resolve();env=environment();rows=[]
    filters={'cpu':film.clip_filter({},960,540,'24/1')}
    try:filters['cuda']=accelerated_filter(source,960,540,'24/1',qa.probe)
    except ValueError:pass
    frames=round(seconds*24)
    def encode(preset,backend,tag):
        out=folder/(tag+'.mp4');config=film.encoding_config(dict(delivery_kind='preview',encoding=dict(preset=preset)))
        args=['ffmpeg','-v','error','-nostdin','-y']
        if backend=='cuda':args+=['-hwaccel','cuda','-hwaccel_output_format','cuda']
        start=time.perf_counter();result=bounded_run(args+['-i',str(source),'-frames:v',str(frames),'-an','-vf',filters[backend],*film.video_encoding_args(config),'-pix_fmt','yuv420p',str(out)],capture_output=True)
        elapsed=time.perf_counter()-start
        valid=result.returncode==0 and film.clip_is_valid(out,frames,24,960,540)
        return dict(preset=preset,backend=backend,seconds=elapsed,valid=valid,file=str(out),error=result.stderr.decode('utf-8',errors='replace')[-1200:] if not valid else '')
    baseline=encode('p5','cpu','baseline');rows.append(baseline)
    if not baseline['valid']:raise RuntimeError('NVENC基准失败；未生成采用配置')
    for backend in filters:
        for preset in ('p3','p4','p5'):
            if backend=='cpu' and preset=='p5':continue
            row=encode(preset,backend,f'{backend}-{preset}');row['ssim']=0
            if row['valid']:
                result=bounded_run(['ffmpeg','-v','info','-i',baseline['file'],'-i',row['file'],'-lavfi','ssim','-f','null','-'],capture_output=True,text=True,encoding='utf-8',errors='replace',check=True)
                match=re.search(r'All:([\d.]+)',result.stderr);row['ssim']=float(match.group(1)) if match else 0
            rows.append(row)
    baseline['ssim']=1
    candidates=[x for x in rows if x['valid'] and x['ssim']>=.995]
    chosen=min(candidates,key=lambda x:x['seconds']);serial=[];parallel=[]
    # Compare equal two-job workloads, including process startup and actual output validation.
    for workers,target in ((1,serial),(2,parallel)):
        for repeat in range(2):
            start=time.perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                jobs=list(pool.map(lambda i:encode(chosen['preset'],chosen['backend'],f'w{workers}-r{repeat}-{i}'),range(2)))
            target.append(dict(seconds=time.perf_counter()-start,valid=all(x['valid'] for x in jobs)))
    workers=2 if all(x['valid'] for x in parallel) and sum(x['seconds'] for x in parallel)<sum(x['seconds'] for x in serial)*.95 else 1
    profile=dict(environment=env,qualified=True,preview_preset=chosen['preset'],backend=chosen['backend'],render_workers=workers,rows=rows,serial=serial,parallel=parallel,scope='540p preview only; SSIM is an objective screen, actual viewing remains pending',source=str(source),source_size=source.stat().st_size,source_mtime=source.stat().st_mtime_ns)
    (folder/'profile.json').write_text(json.dumps(profile,ensure_ascii=False,indent=2),encoding='utf-8');return profile

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('source');parser.add_argument('folder');parser.add_argument('--seconds',type=float,default=8);args=parser.parse_args()
    print(json.dumps(benchmark(args.source,args.folder,args.seconds),ensure_ascii=False,indent=2))
