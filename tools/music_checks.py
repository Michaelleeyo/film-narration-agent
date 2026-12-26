"""Measure music and speech over the adopted timeline and the encoded export."""
import math

import numpy as np

from original_sound_gate import merged
from production_tools import mix_track_filter
from runtime_support import run


RATE = 16000
WINDOW = .2
DEFAULTS = {
    "opening_seconds": 15, "opening_margin_db": 10, "speech_margin_db": 10,
    "active_voice_dbfs": -40, "silence_dbfs": -80, "quiet_music_dbfs": -50,
    "gap_seconds": 1, "masking_seconds": .6, "jump_db": 8,
    "transition_seconds": .5, "abrupt_entry_dbfs": -24,
}


def settings(policy):
    overrides = policy.get("music_checks", {})
    if set(overrides) - DEFAULTS.keys():
        raise ValueError("music_checks 含未知字段")
    cfg = {key: float(overrides.get(key, default)) for key, default in DEFAULTS.items()}
    if (not all(math.isfinite(n) for n in cfg.values())
            or cfg["opening_seconds"] < 0
            or any(cfg[key] < WINDOW for key in ("gap_seconds", "masking_seconds", "transition_seconds"))
            or any(cfg[key] <= 0 for key in ("opening_margin_db", "speech_margin_db", "jump_db"))
            or not -120 <= cfg["silence_dbfs"] < cfg["quiet_music_dbfs"] < 0
            or not cfg["quiet_music_dbfs"] < cfg["abrupt_entry_dbfs"] < 0
            or not -120 <= cfg["active_voice_dbfs"] < 0):
        raise ValueError("配乐检查的电平或时长阈值无效")
    return cfg


def decode(path, stream="a:0", filters=None):
    command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
               "-map", "0:" + stream, "-vn"]
    if filters:
        command += ["-af", filters]
    result = run(command + ["-ar", str(RATE), "-ac", "2", "-f", "f32le", "-"],
                 capture_output=True)
    if result.returncode or not result.stdout:
        raise ValueError(f"配乐检查无法解码 {path}：{result.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)


def track_span(track):
    at = round(float(track.get("at", 0)) * 1000) / 1000
    return at, at + float(track["duration"])


def stem(root, duration, tracks):
    signal = np.zeros((round(duration * RATE), 2), dtype=np.float32)
    for track in tracks:
        stream = str(int(track["stream_index"])) if "stream_index" in track else "a:0"
        data = decode(root / track["file"], stream, mix_track_filter(track))
        offset = round(track_span(track)[0] * RATE)
        size = min(len(data), len(signal) - offset)
        if size > 0:
            signal[offset:offset + size] += data[:size]
    return signal


def db(power):
    return float(10 * np.log10(max(float(power), 1e-16)))


def levels(signal, start, end):
    samples = signal[round(start * RATE):round(end * RATE)]
    if not len(samples):
        return -160., -160.
    # Measure channel energy independently, then average, so stereo phase cannot cancel.
    return db(np.mean(np.square(samples), dtype=np.float64)), db(np.max(np.square(samples)))


def overlap(row, start, end):
    return row[0] < end and start < row[1]


def events_only(events):
    return [event for event in events if event["kind"] == "original"]


def transitions(tracks, events, duration):
    points = {}
    for track in tracks:
        for at in track_span(track):
            points.setdefault(round(at, 3), [])
    for event in events:
        for at in (event["at"], event["at"] + event["duration"]):
            points.setdefault(round(at, 3), []).append(event["id"])
    return [(at, dict(original_events=event_ids,
                      music_tracks=[t["id"] for t in tracks if track_span(t)[0]-.001 <= at <= track_span(t)[1]+.001]))
            for at, event_ids in sorted(points.items()) if 0 < at < duration]


def scan_transitions(signal, duration, track_edges, cfg, measurement, groups):
    findings = []
    for at, contributors in track_edges:
        start = max(0., at - cfg["transition_seconds"])
        end = min(duration, at + cfg["transition_seconds"])
        if min(at - start, end - at) < WINDOW - 1e-6:
            continue
        before, peak_before = levels(signal, start, at)
        after, peak_after = levels(signal, at, end)
        if (max(before, after) <= cfg["quiet_music_dbfs"] or abs(after - before) < cfg["jump_db"]
                or min(before, after) <= cfg["quiet_music_dbfs"] and max(before, after) < cfg["abrupt_entry_dbfs"]):
            continue
        findings.append(dict(code="music_transition_jump" if measurement == "music" else "export_transition_jump",
                             location=round(at, 3), start=round(start, 3), end=round(end, 3),
                             unit_ids=[g["unit_id"] for g in groups if overlap((g["start"], g["end"]), start, end)],
                             **contributors, measurement=measurement, before_dbfs=round(before, 2),
                             after_dbfs=round(after, 2), delta_db=round(after - before, 2),
                             sample_peak_dbfs=round(max(peak_before, peak_after), 2),
                             threshold_db=cfg["jump_db"], next_action="试听交接前后，核对入出点、叠加和淡化"))
    return findings


def original_components(plan, events, cfg, root):
    warnings, evidence = [], {}
    by_id = {e["id"]: e for e in events}
    for track in plan["tracks"]:
        components = track.get("source_components")
        if components is None:
            continue
        event_id = track.get("original_id")
        keys = ("dialogue_stream_index", "background_stream_index")
        if (track["role"] != "original" or event_id not in by_id or event_id in evidence
                or set(components) != set(keys)
                or any(type(components[k]) is not int or components[k] < 0 for k in keys)
                or len(set(components.values())) != 2
                or track.get("stream_index") in components.values()):
            raise ValueError("原声成分必须绑定一个实际原声事件及同一素材内不同的对白、混合背景流")
        at, end = track_span(track)
        duration = end - at
        local = {**track, "at": 0}
        original = stem(root, duration, [local])
        voice, bed = (stem(root, duration, [{**local, "stream_index": components[k]}]) for k in keys)
        reference_db = levels(original, 0, duration)[0]
        residual_db = levels(original - voice - bed, 0, duration)[0]
        relative_error = residual_db - reference_db
        verified = reference_db > cfg["silence_dbfs"] and relative_error <= -35
        evidence[event_id] = dict(status="matched" if verified else "unconfirmed",
                                  original_track=track["id"], streams=components,
                                  reconstruction_error_db=round(relative_error, 2))
        if not verified:
            continue
        # Source stems use the normal speech margin, independent of the opener policy.
        group = dict(kind="bgm", unit_id=event_id, start=0., end=duration)
        result = window_findings(voice, bed, [group], [local], {**cfg, "opening_seconds": 0})
        for row in result["music_near_speech"]:
            warnings.append(dict(code="original_background_near_dialogue", original_events=[event_id],
                                 original_track=track["id"], location=round(at + row["start"], 3),
                                 start=round(at + row["start"], 3), end=round(at + row["end"], 3),
                                 dialogue_dbfs=row["voice_dbfs"], background_dbfs=row["music_dbfs"],
                                 margin_db=row["margin_db"], threshold_db=row["threshold_db"],
                                 next_action="试听并核对原片背景与对白；背景轨可能同时含原片音乐及环境声"))
    return warnings, evidence


def window_findings(voice, music, groups, tracks, cfg):
    findings = {"missing_music_signal": [], "quiet_music": [], "music_near_speech": [], "music_too_low": []}
    bgm = [g for g in groups if g["kind"] == "bgm"]
    for start, end in merged([(g["start"], g["end"]) for g in bgm]):
        runs = {code: [] for code in findings}
        for index in range(math.ceil((end - start) / WINDOW - 1e-9)):
            a = start + index * WINDOW
            b = min(end, a + WINDOW)
            speech, _ = levels(voice, a, b)
            bed, _ = levels(music, a, b)
            margin = cfg["opening_margin_db"] if a < cfg["opening_seconds"] else cfg["speech_margin_db"]
            matches = {
                "missing_music_signal": bed <= cfg["silence_dbfs"],
                "quiet_music": cfg["silence_dbfs"] < bed <= cfg["quiet_music_dbfs"],
                "music_near_speech": speech >= cfg["active_voice_dbfs"] and speech - bed < margin,
                "music_too_low": speech >= cfg["active_voice_dbfs"] and bed > cfg["silence_dbfs"] and speech - bed > 22,
            }
            for code, match in matches.items():
                if not match:
                    continue
                if not runs[code] or a > runs[code][-1][-1][1] + 1e-6:
                    runs[code].append([])
                runs[code][-1].append((a, b, speech, bed, margin))
        for code, sequences in runs.items():
            minimum = cfg["masking_seconds"] if code == "music_near_speech" else cfg["gap_seconds"]
            for sequence in sequences:
                a, b = sequence[0][0], sequence[-1][1]
                if b - a < minimum - 1e-6:
                    continue
                row = (min(sequence, key=lambda r: r[2] - r[3]) if code == "music_near_speech"
                       else max(sequence, key=lambda r: r[2] - r[3] if code == "music_too_low" else r[3]))
                findings[code].append(dict(code=code, location=round(a, 3), start=round(a, 3), end=round(b, 3),
                                           unit_ids=[g["unit_id"] for g in bgm if overlap((g["start"], g["end"]), a, b)],
                                           music_tracks=[t["id"] for t in tracks if overlap(track_span(t), a, b)],
                                           voice_dbfs=round(row[2], 2), music_dbfs=round(row[3], 2),
                                           **({"message": "BGM 过低几乎听不见", "maximum_margin_db": 22} if code == "music_too_low" else {}),
                                           margin_db=round(row[2] - row[3], 2), minimum_seconds=minimum,
                                           threshold_db={"missing_music_signal": cfg["silence_dbfs"],
                                                         "quiet_music": cfg["quiet_music_dbfs"],
                                                         "music_near_speech": row[4],
                                                         "music_too_low": 22}[code],
                                           next_action="对照成片试听并修正配乐电平或实际覆盖"))
    return findings


def listening_ranges(plan, events, cfg, warnings, components=None):
    duration = float(plan["duration"])
    rows = [dict(start=0., end=min(duration, cfg["opening_seconds"]), reason="片头"),
            dict(start=max(0., duration-15), end=duration, reason="片尾")]
    groups = plan.get("sound_design", [])
    narration = []
    for start, end in sorted((g["start"], g["end"]) for g in groups):
        if narration and start <= narration[-1][1] + .75 and not any(
                overlap((ev["at"], ev["at"] + ev["duration"]), narration[-1][1], start) for ev in events):
            narration[-1][1] = max(narration[-1][1], end)
        else:
            narration.append([start, end])
    if narration:
        start, end = max(narration, key=lambda r: r[1] - r[0])
        rows.append(dict(start=start, end=end, reason="连续长旁白"))
    for group in groups:
        if group["kind"] != "bgm":
            rows.append(dict(start=group["start"], end=group["end"], reason="有意干声或环境承托"))
    for event in events:
        assessed = (components or {}).get(event["id"], {}).get("status") == "matched"
        rows.append(dict(start=max(0., event["at"]-2), end=min(duration, event["at"]+event["duration"]+2),
                         reason="原声及前后交接", original_event=event["id"],
                         source_assessment=("对白轨与背景轨已测，背景内各声音仍须试听" if assessed
                                            else "原片混合声的对白、配乐及环境声分量待试听确认")))
    rows.extend(dict(start=w["start"], end=w["end"], reason=w["code"]) for w in warnings)
    return [row for row in sorted(rows, key=lambda r: r["start"]) if row["end"] > row["start"]]


def audit_mix(plan, policy, events, root):
    cfg = settings(policy)
    duration = float(plan["duration"])
    music_tracks = [t for t in plan["tracks"] if t["role"] == "music"]
    groups = plan.get("sound_design", [])
    events = events_only(events)
    warnings, issues = [], []
    if music_tracks:
        music = stem(root, duration, music_tracks)
        if any(group["kind"] == "bgm" for group in groups):
            voice = stem(root, duration, [t for t in plan["tracks"] if t["role"] == "narration"])
            findings = window_findings(voice, music, groups, music_tracks, cfg)
            issues.extend(findings["missing_music_signal"])
            warnings.extend(findings["quiet_music"] + findings["music_near_speech"] + findings["music_too_low"])
        warnings.extend(scan_transitions(music, duration, transitions(music_tracks, [], duration),
                                         cfg, "music", groups))
    original_warnings, components = original_components(plan, events, cfg, root)
    warnings.extend(original_warnings)
    return dict(issues=issues, warnings=warnings, levels="stereo RMS dBFS, 16 kHz",
                window_seconds=WINDOW, thresholds=cfg, original_components=components,
                listening_ranges=listening_ranges(plan, events, cfg, warnings, components))


def audit_export(plan, policy, events, video):
    cfg = settings(policy)
    duration = float(plan["duration"])
    events = events_only(events)
    tracks = [t for t in plan["tracks"] if t["role"] == "music"]
    edges = transitions(tracks, events, duration)
    signal = decode(video)
    if len(signal) / RATE < duration - .05:
        raise ValueError("成片音轨短于混音计划，无法完成配乐交接测量")
    warnings = scan_transitions(signal, duration, edges, cfg, "mixed_export", plan.get("sound_design", []))
    original_levels = []
    for event in events:
        start, end = event["at"], event["at"] + event["duration"]
        level, peak = levels(signal, start, end)
        original_levels.append(dict(original_event=event["id"], start=start, end=end,
                                    mixed_rms_dbfs=round(level, 2), sample_peak_dbfs=round(peak, 2)))
    return dict(result="pass", warnings=warnings, transitions_checked=len(edges),
                levels="stereo RMS and sample peak dBFS, 16 kHz", original_levels=original_levels,
                listening_ranges=warnings)
