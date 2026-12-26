"""Create a new, reviewable mix plan; never modify source media."""
import argparse
import copy
import json
import math
import re
import subprocess
from pathlib import Path

from production_tools import load, save, file_digest

ROOT = Path(__file__).resolve().parent.parent


def calibrate_music(plan, root, speech_margin=17.0, recovery_margin=9.0):
    """Calibrate each continuous bed from decoded, gain-adjusted stereo stems."""
    import numpy as np
    from music_checks import RATE, db, stem

    duration = float(plan['duration'])
    voice = stem(root, duration, [t for t in plan['tracks'] if t['role'] == 'narration'])
    for track in (t for t in plan['tracks'] if t['role'] == 'music'):
        path = root / track['file']
        full_length = float(json.loads(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_format', '-of', 'json', str(path)],
            encoding='utf-8'))['format']['duration'])
        lufs = measure(dict(track, **{'in': 0, 'duration': full_length}), root)
        if not math.isfinite(lufs):
            raise ValueError(f'配乐无可测响度：{path}')
        track['gain_db'] = -16.0 - lufs
        raw = stem(root, duration, [dict(track, envelope=[])])
        start = max(0, round(track['at'] * RATE))
        end = min(len(voice), round((track['at'] + track['duration']) * RATE))
        step = RATE // 5
        pairs = []
        for k in range(start, end, step):
            stop = min(end, k + step)
            a = float(np.mean(voice[k:stop] ** 2))
            b = float(np.mean(raw[k:stop] ** 2))
            if db(a) >= -40 and db(b) > -60:
                pairs.append((a, b))
        baseline = db(np.mean([a for a, _ in pairs])) - db(np.mean([b for _, b in pairs])) if pairs else 0.0
        offset = baseline - speech_margin if pairs else 0.0
        for point in track.get('envelope', []):
            original = point['db']
            if original > -30:
                recovery = min(1.0, max(0.0, (original + 13.0) / 1.5))
                point['db'] = offset + recovery * (speech_margin - recovery_margin)
        track['loudness_calibration'] = dict(input_lufs=lufs, target_lufs=-16, active_windows=len(pairs),
                                             speech_margin_db=speech_margin, recovery_margin_db=recovery_margin)


def measure(track, root):
    path = root / track['file']
    start, duration = float(track.get('in', 0)), float(track['duration'])
    stream = str(int(track['stream_index'])) if 'stream_index' in track else 'a:0'
    filt = f'atrim=start={start}:duration={duration},asetpts=PTS-STARTPTS,loudnorm=I=-16:TP=-1.0:LRA=11:print_format=json'
    result = subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-v', 'info', '-i', str(path),
                             '-map', '0:'+stream, '-vn', '-af', filt, '-f', 'null', '-'],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', check=True)
    matches = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', result.stderr, re.S)
    if not matches:
        raise ValueError(f'无法测量响度: {path}')
    return float(json.loads(matches[-1])['input_i'])


def windows(value):
    if not value:
        return []
    try:
        rows = json.loads(value)
    except json.JSONDecodeError:
        rows = load(value)
    if not isinstance(rows, list):
        raise ValueError('silence-windows 必须是数组')
    for row in rows:
        a, b = float(row['start']), float(row['end'])
        if not math.isfinite(a) or not math.isfinite(b) or not 0 <= a < b or not isinstance(row.get('reason'), str) or not row['reason'].strip():
            raise ValueError('留白范围或原因无效')
    return rows


def envelope_for(track, narration, exclusions, duck, boost, *, quiet_originals=()):
    at, duration = float(track.get('at', 0)), float(track['duration'])
    end = at + duration
    # Piecewise-linear constraints are combined by taking their lower envelope.
    lines = []
    def add(points):
        lines.append(points)
    ordered = []
    for a,b in sorted(narration):
        if ordered and a <= ordered[-1][1]: ordered[-1] = (ordered[-1][0], max(b,ordered[-1][1]))
        else: ordered.append((a,b))
    for a, b in exclusions:
        if b <= at or a >= end: continue
        add([(a-1.5, duck), (a, -75.), (b, -75.), (b+.8, duck)])
    for a,b in quiet_originals:
        if b>at and a<end:
            add([(a-1.5,duck),(a,-35.),(b,-35.),(b+.8,duck)])
    # Clip each line to the music span, then include intersections so the minimum is exact.
    def value(points, t):
        points = sorted(points)
        if t <= points[0][0]: return points[0][1]
        for (x, y), (xx, yy) in zip(points, points[1:]):
            if t <= xx and xx > x: return y+(yy-y)*(t-x)/(xx-x)
        return points[-1][1]
    # Gap boosts are a separate upper baseline; exclusion ramps always take precedence.
    def baseline(t):
        v = duck
        for (_, a), (b, _) in zip(ordered, ordered[1:]):
            if b-a >= .9 and a <= t <= b and not any(x < b and y > a for x,y in exclusions):
                v = max(v, duck + boost * max(0., 1-abs(t-(a+b)/2)/((b-a)/2)))
        return v
    boundaries = {at, end}
    for line in lines:
        boundaries.update(max(at, min(end, p[0])) for p in line)
    for (_, a), (b, _) in zip(ordered, ordered[1:]):
        if b-a >= .9 and not any(x < b and y > a for x,y in exclusions):
            boundaries.update(max(at,min(end,x)) for x in (a,(a+b)/2,b))
    xs = sorted(boundaries)
    def vals(t):
        return [baseline(t)] + [value(line,t) if line[0][0] <= t <= line[-1][0] else duck+max(0.,boost) for line in lines]
    extra=[]
    for a,b in zip(xs,xs[1:]):
        va,vb=vals(a),vals(b)
        for i in range(len(va)):
            for j in range(i):
                d0,d1=va[i]-va[j],vb[i]-vb[j]
                if d0*d1<0: extra.append(a+(b-a)*(-d0)/(d1-d0))
    return [dict(t=round(t-at, 6), db=round(min(vals(t)), 6)) for t in sorted(set(xs+extra))]


def assist(plan, root, narr_target=-19., orig_target=-20., duck=-13., boost=1.5, silence=None):
    plan = copy.deepcopy(plan); silence = silence or []
    if silence and plan.get('sound_design'):
        raise ValueError('现有正式声音门不支持 silence 类型及拆分语段；不能生成会被正式流水线拒绝的方案')
    tracks = plan['tracks']; narration=[]; exclusions=[]
    for track in tracks:
        role=track.get('role'); at=float(track.get('at',0)); duration=float(track['duration'])
        if not all(math.isfinite(x) for x in (at,duration)) or at<0 or duration<=0:
            raise ValueError('轨道时间无效')
        before=float(track.get('gain_db',0)); track['_assist_before']=before
        if role in ('narration','original'):
            level=measure(track, root)
            if math.isfinite(level) and level > -60:
                target=narr_target if role=='narration' else orig_target
                track['gain_db']=before+max(-9., min(9., target-level))
            (narration if role=='narration' else exclusions).append((at, at+duration))
    exclusions.extend((float(x['start']),float(x['end'])) for x in silence)
    for track in tracks:
        if track.get('role')=='music':
            track['envelope']=envelope_for(track,narration,exclusions,duck,boost)
        before=track.pop('_assist_before')
        print(f"{track.get('id', track.get('file','track'))}: {before:.2f} -> {float(track.get('gain_db',0)):.2f} dB; envelope={len(track.get('envelope', []))}")
    if 'sound_design' in plan:
        result=[]
        for group in plan['sound_design']:
            boundaries=sorted({float(group['start']),float(group['end'])} | {max(float(group['start']),min(float(group['end']), float(w[k]))) for w in silence for k in ('start','end')})
            for a,b in zip(boundaries,boundaries[1:]):
                row=copy.deepcopy(group); row.update(start=a,end=b)
                match=next((w for w in silence if float(w['start'])<b and float(w['end'])>a),None)
                if match: row.update(kind='silence',reason=match['reason'])
                result.append(row)
        plan['sound_design']=result
    return plan


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan',required=True); p.add_argument('--output',required=True); p.add_argument('--root',default=str(ROOT)); p.add_argument('--force',action='store_true')
    p.add_argument('--narration-lufs',type=float,default=-19.); p.add_argument('--original-lufs',type=float,default=-20.)
    p.add_argument('--duck-db',type=float,default=-13.); p.add_argument('--gap-boost-db',type=float,default=1.5); p.add_argument('--silence-windows')
    a=p.parse_args(); out=Path(a.output)
    if out.exists() and not a.force: p.error('输出已存在；使用 --force 才能覆盖')
    if out.resolve()==Path(a.plan).resolve(): p.error('输出不能覆盖输入计划')
    if not all(math.isfinite(x) for x in (a.narration_lufs,a.original_lufs,a.duck_db,a.gap_boost_db)): p.error('参数须为有限数值')
    source=load(a.plan); file_digest(a.plan)
    save(out,assist(source,Path(a.root),a.narration_lufs,a.original_lufs,a.duck_db,a.gap_boost_db,windows(a.silence_windows)))

if __name__=='__main__': main()
