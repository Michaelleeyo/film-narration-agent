"""Common FFmpeg media policy and reportable intentional intervals."""
import math
import re
from fractions import Fraction
from pathlib import Path
from qc_gate import config,digest

def rule(key):return config()["rules"][key]

def audio_filter():
    silence=rule("AUDIO.SILENCE");level=rule("AUDIO.LOUDNESS")
    return (f"silencedetect=n={silence['db']}dB:d={silence['detect_seconds']},"
            f"loudnorm=I={level['target_lufs']}:TP={level['peak_dbfs']}:LRA=11:print_format=json")

def video_filter():
    black=rule("VIDEO.BLACK");freeze=rule("VIDEO.FREEZE")
    return f"blackdetect=d={black['detect_seconds']}:pix_th={black['pixel_threshold']},freezedetect=n={freeze['noise_db']}dB:d={freeze['detect_seconds']}"

def waiver(rule_id,start,end,spec,identity):
    for w in spec.get("waivers",[]):
        if (w.get("rule_id")==rule_id and rule(rule_id).get("waivable") and identity==w.get("artifact_sha256")
            and w.get("revision")==spec.get("revision") and spec.get("revision") and
            all(str(w.get(k,"")).strip() for k in ("reason","reviewer","evidence")) and
            0<=float(w["start"])<=start<end<=float(w["end"])):
            return w
    return None

def interval_row(rule_id,start,end,path,spec,identity):
    from film_checks import item
    limits=rule(rule_id)
    seconds=end-start
    if seconds+1e-7<limits["detect_seconds"]:return None
    allowed=waiver(rule_id,start,end,spec,identity)
    try:
        fps = float(Fraction(str(spec.get('fps', ''))))
        tolerance = min(.07, 1.5 / fps) if math.isfinite(fps) and fps > 0 else 0.
    except (ValueError, ZeroDivisionError):
        tolerance = 0.
    creative=next((row for row in spec.get('external_visual_intervals',())
                   if row['start']<=start+tolerance and end<=row['end']+tolerance),None) if rule_id in ('VIDEO.BLACK','VIDEO.FREEZE') else None
    severe=seconds>limits["block_above_seconds"]+1e-7
    return item(rule_id,"warning" if creative or allowed or not severe else "fail",path,
                dict(start=start,end=end,duration=seconds,artifact_sha256=identity,
                     severity="BLOCKER" if severe and not creative else "WARN",disposition="WAIVED" if allowed else "OPEN",waiver=allowed,creative_review=creative),
                "有意保留已登记" if allowed else "按时间码核对成片")

def timed_rows(trace,path,duration,spec):
    result=[];identity=None
    for key,prefix,delimiter in [("VIDEO.BLACK","black",":"),("VIDEO.FREEZE","freeze","[=:]"),("AUDIO.SILENCE","silence",":")]:
        start=None
        for match in re.finditer(rf"{prefix}_(start|end)\s*{delimiter}\s*([-\d.e+]+)",trace):
            pos=float(match[2])
            if match[1]=="start":start=max(0,pos)
            elif start is not None:
                identity=identity or digest(path)
                row=interval_row(key,start,min(duration,pos),path,spec,identity)
                if row:result.append(row)
                start=None
        if start is not None and start<duration:
            identity=identity or digest(path)
            row=interval_row(key,start,duration,path,spec,identity)
            if row:result.append(row)
    return result

def waiver_rows(path,spec):
    from film_checks import item
    rows=[];sha=digest(path) if spec.get("waivers") else None
    for i,w in enumerate(spec.get("waivers",[])):
        key=w.get("rule_id")
        valid=key in config()["rules"] and config()["rules"][key].get("waivable") and all(w.get(k) for k in ("reason","reviewer","evidence","revision"))
        try:valid=valid and w["artifact_sha256"]==sha and w["revision"]==spec.get("revision") and 0<=float(w["start"])<float(w["end"])<=spec["duration"]+.001
        except (KeyError,TypeError,ValueError):valid=False
        if not valid:rows.append(item("WAIVER.SCOPE","fail",path,{"index":i,"rule_id":key},"登记可豁免规则的本版范围及依据"))
    return rows

def replay_rows(shots,path,spec):
    from film_checks import item
    seen={};rows=[];identity=None
    for shot in shots:
        source=shot.get("source_identity",shot["source"])
        first,last,at=(float(shot[k]) for k in ("in","out","at"))
        for prev_start,prev_end in seen.get(source,[]):
            a,b=max(first,prev_start),min(last,prev_end)
            if b-a<=rule("EDL.REPLAY")["overlap_seconds"]:continue
            identity=identity or digest(path)
            start,end=at+a-first,at+b-first
            w=waiver("EDL.REPLAY",start,end,spec,identity)
            external=spec.get('external_visual_review') is True
            rows.append(item("EDL.REPLAY","warning" if w or external else "fail",path,dict(start=start,end=end,source=source,
                source_range=[a,b],disposition="WAIVED" if w else "OPEN",waiver=w,
                creative_review=external),"核对剧情回放及采用区间"))
        seen.setdefault(source,[]).append((first,last))
    return rows

def duration_ok(video,sound,total,expected):
    tolerance=rule("AV.DURATION")["seconds"]
    try:
        v,a=float(video["duration"]),float(sound["duration"])
        return all(math.isfinite(x) and x>0 for x in (v,a,total)) and abs(v-a)<tolerance-1e-9 and (not expected or abs(total-expected)<tolerance-1e-9)
    except (ValueError,TypeError,KeyError):return False

def fps_ok(actual,wanted):
    try:return not wanted or Fraction(actual)==Fraction(str(wanted))
    except (ValueError,ZeroDivisionError):return False
