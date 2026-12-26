"""Explicitly authorized, identity-bound subtitle timing review workflow."""
import difflib
import math
import re
from pathlib import Path
from handoff_tools import stamp
from production_tools import file_digest, load, save
from subtitle_layout import layout, coalesce_zero_duration, normalize

def segment_guided_words(text, duration, row):
    """Estimate character-level bounds from Whisper segment timestamps when available."""
    segs = [s for s in (row.get('qa') or {}).get('segments', [])
            if normalize(s.get('text', '')) and float(s.get('end', 0)) > float(s.get('start', 0))]
    ref_norm = [normalize(ch) for ch in text]
    ref_pos = [i for i, piece in enumerate(ref_norm) if piece]
    if not segs or not ref_pos:
        return [{'word': char, 'start': duration * i / len(text), 'end': duration * (i + 1) / len(text)}
                for i, char in enumerate(text)]
    ref_chars = ''.join(ref_norm[i] for i in ref_pos)
    asr_chars, asr_bounds = [], []
    last_t = 0.0
    for seg in segs:
        norm_seg = normalize(seg['text'])
        s0 = max(last_t, min(duration, float(seg['start'])))
        s1 = max(s0, min(duration, float(seg['end'])))
        if s1 <= s0 or not norm_seg:
            continue
        k = len(norm_seg)
        for j, ch in enumerate(norm_seg):
            asr_chars.append(ch)
            asr_bounds.append((s0 + (s1 - s0) * j / k, s0 + (s1 - s0) * (j + 1) / k))
        last_t = s1
    if not asr_chars:
        return [{'word': char, 'start': duration * i / len(text), 'end': duration * (i + 1) / len(text)}
                for i, char in enumerate(text)]
    asr_str = ''.join(asr_chars)
    anchors = {}
    for block in difflib.SequenceMatcher(None, ref_chars, asr_str, autojunk=False).get_matching_blocks():
        for step in range(block.size):
            r_idx = block.a + step
            a_idx = block.b + step
            anchors[r_idx] = asr_bounds[a_idx]
    n_ref = len(ref_pos)
    starts = [None] * n_ref
    ends = [None] * n_ref
    last_end = 0.0
    for r_idx in range(n_ref):
        if r_idx in anchors:
            t0, t1 = anchors[r_idx]
            if t0 >= last_end - 1e-6 and t1 > t0:
                starts[r_idx] = max(last_end, t0)
                ends[r_idx] = min(duration, t1)
                last_end = ends[r_idx]
    # Fill unmatched character runs monotonically inside surrounding known anchors.
    pos = 0
    while pos < n_ref:
        if starts[pos] is not None:
            pos += 1
            continue
        end_pos = pos
        while end_pos < n_ref and starts[end_pos] is None:
            end_pos += 1
        left_t = ends[pos - 1] if pos > 0 else 0.0
        right_t = starts[end_pos] if end_pos < n_ref else duration
        count = end_pos - pos
        if end_pos == n_ref and pos > 0 and right_t - left_t < 1e-4 * count:
            left_t = max(starts[pos - 1] + 1e-4 if starts[pos - 1] is not None else 0.0, right_t - 1e-4 * count)
            ends[pos - 1] = left_t
        span = max(1e-4 * count, right_t - left_t)
        for step, k in enumerate(range(pos, end_pos)):
            starts[k] = min(duration, left_t + span * step / count)
            ends[k] = min(duration, left_t + span * (step + 1) / count)
        pos = end_pos
    char_spans = [None] * len(text)
    for k, orig_i in enumerate(ref_pos):
        a = max(0.0, float(starts[k]))
        b = min(duration, max(a + 1e-5, float(ends[k])))
        char_spans[orig_i] = (a, b)
    words = []
    cur = 0.0
    for i, char in enumerate(text):
        if char_spans[i] is not None:
            a, b = char_spans[i]
            a = max(cur, a)
            b = max(a + 1e-5, min(duration, b))
            words.append({'word': char, 'start': a, 'end': b})
            cur = b
        else:
            words.append({'word': char, 'start': cur, 'end': min(duration, cur + 1e-5)})
    return words


def automatic_narration(unit,row,event,root,policy,fits_pixels):
    wav=Path(root)/row['file']
    if file_digest(wav)!=row['sha256']:
        raise ValueError('自动字幕回退引用的 WAV 已变化')
    text=unit['text']
    duration=min(event['duration'],row['duration_seconds'])
    words=segment_guided_words(text,duration,row)
    protected=[*policy.get('protected_terms',[]),
               *(edit['source'] for edit in unit.get('pronunciation_edits',[]))]
    cues=layout(text,words,policy.get('max_line_chars',22),policy.get('max_lines',2),fits_pixels,protected)
    return align_to_pauses(cues,wav,duration)


def source_dialogue(cues,event):
    start,end=event['source_in'],event['source_out']
    return [{'text':c['text'],'start':max(start,c['start'])-start,
             'end':min(end,c['end'])-start} for c in cues
            if c['start']<end and c['end']>start]


def extract_source_subtitles(source,index):
    from tempfile import TemporaryDirectory
    from editorial_tools import canonical_cues
    from runtime_support import run
    if type(index) is not int or index<0:
        raise ValueError('缺少原片简体字幕流序号')
    with TemporaryDirectory() as directory:
        target=Path(directory)/'source.srt'
        run(['ffmpeg','-nostdin','-v','error','-i',str(source),'-map',f'0:{index}',
             '-c:s','srt',str(target)],capture_output=True,check=True)
        return canonical_cues(target) if target.read_text(encoding='utf-8-sig').strip() else []

def align_to_pauses(cues, wav, duration):
    from runtime_support import run
    process = run(['ffmpeg','-nostdin','-hide_banner','-i',str(wav),
                   '-af','silencedetect=noise=-35dB:d=0.15','-f','null','-'],
                  capture_output=True, text=True, encoding='utf-8', errors='replace', check=True)
    pauses = []
    start = None
    for kind, value in re.findall(r'silence_(start|end):\s*([0-9.]+)',process.stderr):
        if kind == 'start':
            start = float(value)
        elif start is not None:
            pauses.append((start,min(duration,float(value))))
            start = None
    for left, right in zip(cues, cues[1:]):
        boundary = (left['end'] + right['start']) / 2
        nearby = [(a,b) for a,b in pauses if a >= left['start'] + .15
                  and b <= right['end'] - .15 and abs((a+b)/2-boundary) <= .6]
        if nearby:
            left['end'], right['start'] = min(nearby, key=lambda pair: abs(sum(pair)/2-boundary))
    return cues

def build(spec,root,units,manifest,events,authorization,forced,existing):
    if (authorization.get('enabled') is not True or authorization.get('mode')!='deferred_subtitle_timing_review'
        or authorization.get('episode')!=spec.get('episode') or authorization.get('units_sha256')!=stamp(units)):
        raise ValueError('字幕时序后置审看授权或稿件身份不符')
    by_unit={u['id']:u for u in units}; rows={r['id']:r for r in manifest['segments']}
    by_event={e['id']:e for e in events}; probes={x['id']:x for x in forced['items']}
    fixes=dict(existing); pending=[]
    for key,identity in authorization['events'].items():
        e=by_event[key]
        if e['kind']!='narration' or stamp(e)!=identity: raise ValueError('授权事件身份不符：'+key)
        u,row=by_unit[key],rows[key]
        if not row.get('eligible') or row['text']!=u['text'] or abs(row['duration_seconds']-e['duration'])>.03 or file_digest(Path(root)/row['file'])!=row['sha256']:
            raise ValueError('配音清单或WAV身份无效：'+key)
        probe=probes[key]
        if probe['wav_sha256']!=row['sha256']:raise ValueError('强制对齐WAV身份不符')
        words=[{'word':x['text'],'start':float(x['start']),'end':float(x['end'])} for x in probe['words']]
        protected=list(spec.get('subtitle_policy',{}).get('protected_terms',[]))+[x['source'] for x in u.get('pronunciation_edits',[])]
        try:
            words,_=coalesce_zero_duration(words)
            last=0
            for w in words:
                if not (last<=w['start']<w['end']<=e['duration']): raise ValueError('词界无效')
                last=w['end']
            cues=layout(u['text'],words,22,2,protected=protected)
            method='强制对齐词界'
        except ValueError:
            # Fallback estimates whole-phrase timing, never claims word-level verification.
            text=u['text']; duration=e['duration']
            words=segment_guided_words(text,duration,row)
            cues=layout(text,words,22,2,protected=protected)
            cues=align_to_pauses(cues,Path(root)/row['file'],duration)
            method='按实际静音停顿及字符比例估计，待审'
        fixes[key]={'wav_sha256':row['sha256'],'event_sha256':stamp(e),'cues':cues,'evidence':'用户授权字幕时序后置审看；'+method+'；实际听看待审。'}
        pending.append({'id':key,'event_sha256':stamp(e),'wav_sha256':row['sha256'],'status':'自动对齐回退—待成片人工审看','method':method})
    return fixes,pending
def verify_authorization(spec,root,units,events,fixes):
    path=spec.get('deferred_subtitle_timing_review')
    if not path:return
    auth=load(Path(root)/path)
    if auth.get('enabled') is not True or auth.get('mode')!='deferred_subtitle_timing_review' or auth.get('episode')!=spec.get('episode') or auth.get('units_sha256')!=stamp(units):
        raise ValueError('字幕授权身份不符')
    by_id={x['id']:x for x in events}
    for key,digest in auth.get('events',{}).items():
        if key not in by_id or by_id[key]['kind']!='narration' or stamp(by_id[key])!=digest or fixes.get(key,{}).get('event_sha256')!=digest:
            raise ValueError('字幕授权事件身份失效：'+key)
