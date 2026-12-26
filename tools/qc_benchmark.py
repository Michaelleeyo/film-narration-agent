"""Reproducible isolated 1080p streaming benchmark; only synthetic media."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import threading
import time
import psutil
from frame_coverage import scan
from qc_gate import atomic,config

def ff(*args):
    subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-nostdin","-y",*map(str,args)],check=True)

def measured(spec,folder,candidate):
    stats=dict(peak_rss_bytes=0,peak_temporary_bytes=0,frame_image_files_seen=0)
    cpus={};running=threading.Event()
    parent=psutil.Process()
    scratch=folder/"扫描临时目录";scratch.mkdir(exist_ok=True)
    def sample():
        while not running.is_set():
            rss=0
            for p in [parent,*parent.children(recursive=True)]:
                try:
                    rss+=p.memory_info().rss
                    c=p.cpu_times();cpus[p.pid]=c.user+c.system
                except (psutil.NoSuchProcess,psutil.AccessDenied):pass
            stats["peak_rss_bytes"]=max(stats["peak_rss_bytes"],rss)
            sizes=0
            for p in scratch.rglob("*"):
                try:
                    if p.is_file():
                        sizes+=p.stat().st_size
                        if p.suffix in (".png",".jpg",".bmp",".ppm"):stats["frame_image_files_seen"]+=1
                except FileNotFoundError:pass
            stats["peak_temporary_bytes"]=max(stats["peak_temporary_bytes"],sizes)
            running.wait(.10)
    before=parent.cpu_times();monitor=threading.Thread(target=sample,daemon=True)
    old=tempfile.tempdir;tempfile.tempdir=str(scratch);monitor.start();t=time.perf_counter()
    try:result=scan(spec,folder,candidate)
    finally:
        elapsed=time.perf_counter()-t;running.set();monitor.join();tempfile.tempdir=old
    elapsed_frames=result["expected_frames"];wall=round(elapsed,3)
    return dict(**stats,wall_seconds=wall,frames=elapsed_frames,decoded=result["decoded_frames"],
                covered=result["scanned"],missing=result["missing"],status=result["result"],error=result.get("error"),
                mismatches=len(result["mismatches"]),fps=round(elapsed_frames/elapsed,2),
                realtime=round(elapsed_frames/24/elapsed,2),sampled_cpu_core_seconds=round(sum(cpus.values())-before.user-before.system,2))

def run_benchmark(out,long_seconds=120):
    with tempfile.TemporaryDirectory(prefix="film-qc-benchmark-") as tmp:
        folder=Path(tmp);source=folder/"合成原片.mp4"
        ff("-f","lavfi","-i",f"testsrc2=size=1920x1080:rate=24:duration={long_seconds}",
           "-c:v","libx264","-threads","4","-preset","ultrafast","-crf","16","-pix_fmt","yuv420p",source)
        stats={}
        for key,seconds in (("single",6),("whole",long_seconds)):
            candidate=folder/(key+".mp4")
            ff("-i",source,"-t",seconds,"-map","0:v:0","-c:v","copy",candidate)
            shots=[{"source":str(source),"in":a,"out":min(seconds,a+6),"at":a} for a in range(0,seconds,6)]
            edl=folder/(key+".json");edl.write_text(json.dumps(shots),encoding="utf-8")
            spec=dict(edl=str(edl),source=str(source),size=[1920,1080],fps="24/1",burn_subtitles=False)
            stats[key]=measured(spec,folder,candidate)
        result=dict(hardware=platform.processor(),logical_cpus=psutil.cpu_count(),python=platform.python_version(),
                    ffmpeg=subprocess.check_output(["ffmpeg","-version"],text=True).splitlines()[0],
                    source="原生 1920×1080、24 fps 动态 testsrc2；独立封装的交付流；无字幕和角标；冷启动，不复用上期覆盖",
                    sample_scope="每 100 ms 抽样 Python 与全部 FFmpeg 子进程的工作集之和、专用临时目录逻辑文件大小；CPU 时间仅为采样估计",
                    settings=config()["rules"]["VIDEO.FRAME_COVERAGE"],samples=stats)
        atomic(out,json.dumps(result,ensure_ascii=False,indent=2))
        if any(s["status"]!="PASS" or s["missing"] for s in stats.values()):raise ValueError(result)
        return result

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("report",type=Path);p.add_argument("--seconds",type=int,default=120)
    args=p.parse_args();print(json.dumps(run_benchmark(args.report,args.seconds),ensure_ascii=False,indent=2))
