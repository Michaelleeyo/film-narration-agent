"""Stream the delivered frames and reconstruct each reference shot from its original."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np

from qc_gate import atomic, config, digest, read, stamp
import render_support as rs

RULE="VIDEO.FRAME_COVERAGE"

@contextmanager
def decoder(args, threads="0"):
    # stderr can fill a second pipe while the caller is reading rawvideo.
    t = str(threads)
    thread_args = ["-threads", t] + (["-filter_threads", t, "-filter_complex_threads", t] if t != "0" else [])
    with tempfile.TemporaryFile() as log:
        proc=subprocess.Popen(["ffmpeg","-nostdin","-v","error","-xerror",*thread_args,*map(str,args)],
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=log)
        try:
            yield proc.stdout
            if proc.wait()!=0:
                log.seek(0)
                raise ValueError("FFmpeg 解码失败："+log.read(2048).decode(errors="replace"))
        finally:
            proc.stdout.close()
            if proc.poll() is None:proc.kill()
            proc.wait()

def grouped_ranges(mask):
    output=[]
    for i,active in enumerate(mask):
        if active:
            if output and output[-1][1]==i:output[-1][1]=i+1
            else:output.append([i,i+1])
    return output

def frame_ids(video,fps):
    # Full-resolution decoded samples and their actual PTS determine safe reuse.
    values=[]; tb=None
    args=["-i",video,"-map","0:v:0","-an","-fps_mode","passthrough","-f","framehash","-hash","sha256","-"]
    with decoder(args) as pipe:
        for raw in pipe:
            line=raw.decode("ascii").strip()
            if line.startswith("#tb 0:"):tb=Fraction(line.split(":",1)[1].strip())
            if not line or line.startswith("#"):continue
            fields=[x.strip() for x in line.split(",")]
            if tb is None or abs(Fraction(int(fields[2]))*tb-len(values)/fps)>Fraction(1,1000):
                raise ValueError("交付帧 PTS 与 EDL 帧位置不符")
            values.append(stamp([str(tb),fields[2],fields[3],fields[4],fields[5]]))
    return values

def difference(actual,expected,w,h,tile):
    a=np.frombuffer(actual,dtype=np.uint8).reshape(h,w,3)
    b=np.frombuffer(expected,dtype=np.uint8).reshape(h,w,3)
    delta=np.abs(np.subtract(a,b,dtype=np.int16)).max(axis=2)
    return float(delta.reshape(h//tile,tile,w//tile,tile).mean(axis=(1,3)).max())

def geometry(shots,rate):
    groups=[];pos=0
    from film import coalesce_render_shots
    for shot in coalesce_render_shots(shots):
        a=round(float(shot["at"])*rate)
        b=round((shot["at"]+shot["out"]-shot["in"])*rate)
        if a!=pos or b<=a:raise ValueError(f"EDL 帧区间缺口或重叠 {pos}/{a}/{b}")
        groups.append((a,b,shot));pos=b
    if not groups:raise ValueError("缺少 EDL 镜头")
    return groups,pos

def scan(spec,root,video,previous=None):
    from film import clip_filter
    from original_sync_checks import video_origin
    from mosaic_reference import read_recipe, replay_source, replay_postpack
    started=time.perf_counter()
    rule=config()["rules"][RULE];w,h=rule["compare_size"];tile=rule["tile"]
    rate=Fraction(str(spec["fps"]));root=Path(root);video=Path(video).resolve()
    try:
        groups,count=geometry(read(root/spec["edl"]),float(rate))
    except (OSError,TypeError,ValueError,KeyError) as exc:
        invalid=dict(rule_id=RULE,expected_frames=None,decoded_frames=0,scanned=[],reused=[],seams=[],missing=["EDL范围未知"],mismatches=[],segments=[],result="FAIL",error=str(exc))
        invalid["seal"]=stamp(invalid)
        return invalid
    report=dict(rule_id=RULE,expected_frames=count,decoded_frames=0,scanned=[],reused=[],seams=[],
                missing=[[0,count]],mismatches=[],segments=[],fps=str(rate),reference_hashes={},result="FAIL")
    marks=bytearray(count);reuse=bytearray(count);seams=bytearray(count)
    checked_hashes={};source_stats={}
    def source_hash(path):
        path=Path(path).resolve()
        if path not in checked_hashes:
            source_stats[path]=(path.stat().st_size,path.stat().st_mtime_ns)
            checked_hashes[path]=digest(path)
        return checked_hashes[path]
    try:
        if spec.get("render_strategy","segmented") not in ("segmented","legacy"):raise ValueError("未知渲染方式")
        video_id=digest(video);report["video_sha256"]=video_id
        ids=frame_ids(video,rate);report["decoded_frames"]=len(ids)
        report["absent_delivery_frames"]=[[len(ids),count]] if len(ids)<count else []
        report["extra_delivery_frames"]=[[count,len(ids)]] if len(ids)>count else []
        if count!=len(ids):raise ValueError("交付帧数与独立 EDL 不一致")
        prepack,postpack=read_recipe(spec,root,groups,count)
        if spec.get("mosaic_reference"):
            report["mosaic_reference_sha256"]=spec["mosaic_reference"]["sha256"]
        prior_ok=bool(previous and previous.get("result")=="PASS" and previous.get("seal")==stamp({k:v for k,v in previous.items() if k!="seal"}))
        prior={(s["start"],s["end"]):s["identity"] for s in previous["segments"]} if prior_ok else {}
        plans=[]; changed=[]
        duration=count/float(rate)
        with tempfile.TemporaryDirectory(prefix="film-qc-reference-") as scratch:
            folder=Path(scratch)
            reconstructed={}
            for a,b,shot in groups:
                src,at=video_origin(shot,root)
                if src==video or at<0 or shot.get("speed",1)!=1:raise ValueError("独立原片位置无效")
                if spec.get("source") and src!=(root/spec["source"]).resolve():raise ValueError("比对源与采用原片不符")
                recipe=rs.packaging(spec,shot,spec["fps"],duration,folder,lambda p:(root/p).resolve(),source_hash)
                if spec.get("render_strategy")=="legacy" and spec.get("burn_subtitles"):
                    # Legacy applies global subtitles after concatenation. Evaluate on the global clock.
                    recipe=dict(recipe,cues=rs.local_cues((root/spec["subtitle"]).read_text(encoding="utf-8-sig"),0,duration,spec["fps"] if spec.get("subtitle_policy",{}).get("frame_alignment") else None))
                source_ref=shot.get("source_reference",{})
                key=source_ref.get("cache_sha256")
                pre=prepack.get(key)
                post={n:rect for n,rect in postpack.items() if a<=n<b}
                reference,seek=src,at
                sdr_receipt=source_ref.get("cache_receipt")
                if pre:
                    seek=float(shot["in"])-float(shot.get("origin",0))
                    if (source_hash(src)!=pre["source_sha256"] or pre["source_in"]!=source_ref["source_in"]
                            or source_hash(root/shot["source"])!=key or seek<0
                            or round(seek*float(rate))+b-a>pre["frames"]):
                        raise ValueError("马赛克原片、缓存或入出点与绑定不符")
                    if key not in reconstructed:
                        reconstructed[key]=replay_source(spec,src,pre,folder)
                    reference=reconstructed[key]
                elif sdr_receipt:
                    from sdr_cache import verify as verify_sdr
                    cache_path=(root/shot["source"]).resolve()
                    receipt_path=(root/sdr_receipt).resolve()
                    if key not in reconstructed:
                        verify_sdr(src,cache_path,receipt_path,root)
                        reconstructed[key]=cache_path
                    if source_hash(cache_path)!=key:
                        raise ValueError("SDR缓存哈希与绑定不符")
                    reference=cache_path
                    seek=float(shot["in"])-float(shot.get("origin",0))
                identity_parts=[rule,str(rate),spec["size"],a,b,at,source_hash(src),recipe,shot.get("privacy_mask"),spec.get("render_strategy","segmented"),ids[a:b]]
                if pre or post:
                    identity_parts += [report["mosaic_reference_sha256"], pre, post, spec.get("encoding")]
                if sdr_receipt:
                    identity_parts += [key, source_hash(root/sdr_receipt)]
                identity=stamp(identity_parts)
                plans.append((a,b,shot,reference,seek,recipe,post));changed.append(prior.get((a,b))!=identity)
                report["reference_hashes"][str(src)]=source_hash(src)
                report["segments"].append(dict(start=a,end=b,identity=identity))
            # Conservatively remeasure both adjoining groups. Decode independent references only where needed.
            measure=[v or (i>0 and changed[i-1]) or (i+1<len(changed) and changed[i+1]) for i,v in enumerate(changed)]
            for i,(a,b,*_) in enumerate(plans):
                if i and (changed[i] or changed[i-1]):
                    margin=rule["seam_frames"];lo=max(0,a-margin);hi=min(count,a+margin)
                    seams[lo:hi]=bytes([1])*(hi-lo)
            pixels=w*h*3
            down=f"scale={w}:{h},format=rgb24"
            if not any(measure):
                # frame_ids already decoded the full video and proved len(ids)==count and PTS continuity.
                reuse[:]=b"\x01"*count
            else:
                def decode_ref(idx, plan_item):
                    a,b,shot,src,at,recipe,post=plan_item
                    shot_folder=folder/f"shot-{idx:04d}";shot_folder.mkdir(exist_ok=True)
                    base=clip_filter(shot,*spec["size"],spec["fps"])
                    legacy=spec.get("render_strategy")=="legacy"
                    local_recipe=recipe
                    if legacy:
                        base+=f",setpts=PTS+{a}/(({rate})*TB)"
                        if local_recipe["badge"]:
                            local_recipe=dict(local_recipe,badge=dict(local_recipe["badge"],hide=spec["badge"].get("hide",[])))
                    extra,graph=rs.packaged_filter(base,local_recipe,shot_folder)
                    seek_args=["-ss",f"{at:.6f}","-i",src]
                    if post:
                        args=replay_postpack(spec,[*seek_args,*extra,*graph],post,a,b,shot_folder)+["-vf",down]
                    else:
                        graph[1]+=f";{graph[-1]}{down}[qc]"
                        graph[-1]="[qc]"
                        args=[*seek_args,*extra,*graph]
                    with decoder([*args,"-an","-frames:v",b-a,"-fps_mode","passthrough","-f","rawvideo","-"],threads="2") as ref:
                        return ref.read((b-a)*pixels)

                workers=int(os.environ.get("FILM_QC_REF_WORKERS",min(6,max(1,(os.cpu_count() or 4)//2))))
                window=max(2,workers*2)
                rescan_indices=[idx for idx,flag in enumerate(measure) if flag]
                with ThreadPoolExecutor(max_workers=workers) as pool, decoder(["-i",video,"-map","0:v:0","-an","-vf",down,"-fps_mode","passthrough","-f","rawvideo","-"]) as dest:
                    pending=deque()
                    cursor_pos=0
                    while cursor_pos<len(rescan_indices) and len(pending)<window:
                        ridx=rescan_indices[cursor_pos];cursor_pos+=1
                        pending.append((ridx,pool.submit(decode_ref,ridx,plans[ridx])))
                    for idx,((a,b,*_),rescan) in enumerate(zip(plans,measure)):
                        if not rescan:
                            for i in range(a,b):
                                if len(dest.read(pixels))!=pixels:raise ValueError("交付画面管道提前结束")
                                reuse[i]=1
                            continue
                        ridx,fut=pending.popleft()
                        assert ridx==idx
                        if cursor_pos<len(rescan_indices):
                            nidx=rescan_indices[cursor_pos];cursor_pos+=1
                            pending.append((nidx,pool.submit(decode_ref,nidx,plans[nidx])))
                        ref_bytes=fut.result()
                        for i in range(a,b):
                            actual=dest.read(pixels)
                            off=(i-a)*pixels
                            expected=ref_bytes[off:off+pixels]
                            if len(actual)!=pixels or len(expected)!=pixels:raise ValueError(f"第 {i} 帧管道短读")
                            residual=difference(actual,expected,w,h,tile)
                            if residual>rule["max_tile_error"]:
                                report["mismatches"].append(dict(frame=i,max_tile_error=round(residual,3)))
                            marks[i]=1
                    if dest.read(1):raise ValueError("交付画面管道超出 EDL 末帧")
        if any((p.stat().st_size,p.stat().st_mtime_ns)!=st for p,st in source_stats.items()):raise ValueError("参考源在扫描期间发生变化")
        if digest(video)!=video_id:raise ValueError("比对期间交付文件已变化")
        if spec.get("mosaic_reference") and digest(root/spec["mosaic_reference"]["path"])!=report["mosaic_reference_sha256"]:
            raise ValueError("比对期间马赛克坐标已变化")
        report["result"]="FAIL" if report["mismatches"] else "PASS"
    except (OSError,TypeError,ValueError,RuntimeError,KeyError,subprocess.SubprocessError) as exc:
        report["error"]=str(exc)
    report.update(scanned=grouped_ranges(marks),reused=grouped_ranges(reuse),seams=grouped_ranges(seams),
                  missing=grouped_ranges(not (a or b) for a,b in zip(marks,reuse)),seconds=round(time.perf_counter()-started,4))
    if report["missing"] or any(s and not m for s,m in zip(seams,marks)):report["result"]="FAIL"
    report["seal"]=stamp(report)
    return report

def check(spec,root,video,folder):
    from film_checks import item
    path=Path(folder)/"全帧覆盖.json"
    try:
        prior=read(path) if path.is_file() else None
    except (ValueError,OSError):prior=None
    result=scan(spec,root,video,prior)
    atomic(path,json.dumps(result,ensure_ascii=False,indent=2))
    return item(RULE,"pass" if result["result"]=="PASS" else "fail",video,
                {k:result[k] for k in ("expected_frames","decoded_frames","scanned","reused","seams","missing","mismatches","seal")}|
                {"coverage_report":str(path),"error":result.get("error")})
