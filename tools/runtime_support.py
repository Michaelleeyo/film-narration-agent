"""Bounded subprocess lifetime, progress-aware supervision and resource preflight."""
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path


def stop(process):
    if process.poll() is not None:return
    if os.name=='nt':
        subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],capture_output=True,timeout=15)
    else:process.kill()
    process.wait(timeout=15)


def run(args,timeout=None,**kwargs):
    timeout=float(timeout or os.environ.get('FILM_COMMAND_TIMEOUT','1800'))
    check=kwargs.pop('check',False);capture=kwargs.pop('capture_output',False);data=kwargs.pop('input',None)
    if capture:kwargs.update(stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    if data is not None:kwargs['stdin']=subprocess.PIPE
    with subprocess.Popen(args,**kwargs) as process:
        try:out,err=process.communicate(input=data,timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            stop(process)
            raise RuntimeError(f'外部命令超时（{timeout:g}秒）：{Path(str(args[0])).name}；已停止进程树，先诊断不原样重跑') from exc
        except BaseException:
            stop(process);raise
        result=subprocess.CompletedProcess(args,process.returncode,out,err)
        if check:result.check_returncode()
        return result


def lines(process,stall_seconds=1800):
    """A blocked stdout read must not keep a dead worker alive indefinitely."""
    events=queue.Queue()
    def pump():
        try:
            for line in process.stdout:events.put(line)
        finally:events.put(None)
    thread=threading.Thread(target=pump,daemon=True);thread.start()
    try:
        while True:
            try:line=events.get(timeout=stall_seconds)
            except queue.Empty:
                raise RuntimeError(f'工作器连续{stall_seconds:g}秒没有输出；已终止本次进程，保留落盘产物')
            if line is None:break
            yield line
        try:process.wait(timeout=stall_seconds)
        except subprocess.TimeoutExpired:raise RuntimeError('工作器关闭输出后未退出')
    finally:
        stop(process)
        thread.join(timeout=2)


def resources(spec,folder,root):
    """Estimate peak incremental media space per volume and actually test writes."""
    import json,math
    root=Path(root);folder=Path(folder)
    duration=float(spec.get('estimated_duration_seconds',1200))
    delivery=root/spec['delivery'] if spec.get('delivery') else None
    if delivery and delivery.is_file():duration=float(json.loads(delivery.read_text(encoding='utf-8-sig')).get('duration',duration))
    if not math.isfinite(duration) or duration<=0:raise ValueError('资源预算时长须为正数')
    # 3 stereo PCM buffers + narration, 2 video copies at a conservative 20 Mbps.
    estimates=[(folder,64*1024**2),
               (root/spec.get('work_directory',str(folder)),duration*(3*48000*2*2+24000*2+20_000_000/8)),
               ((root/spec['output_video']).parent if spec.get('output_video') else folder,duration*20_000_000/8)]
    volumes={}
    for directory,estimate in estimates:
        directory=directory.resolve();directory.mkdir(parents=True,exist_ok=True)
        probe=directory/('.write-probe-'+uuid.uuid4().hex)
        try:
            with probe.open('xb') as stream:stream.write(b'film-preflight');stream.flush();os.fsync(stream.fileno())
        finally:probe.unlink(missing_ok=True)
        key=directory.anchor
        entry=volumes.setdefault(key,dict(free_bytes=shutil.disk_usage(directory).free,estimated_bytes=0,paths=[]))
        entry['estimated_bytes']+=int(estimate*1.25);entry['paths'].append(str(directory))
    floor=float(spec.get('min_free_gb',8))*1024**3
    for row in volumes.values():row['required_bytes']=max(floor,row['estimated_bytes']);row['pass']=row['free_bytes']>=row['required_bytes']
    return dict(assumed_duration_seconds=duration,volumes=volumes,passed=all(x['pass'] for x in volumes.values()))
