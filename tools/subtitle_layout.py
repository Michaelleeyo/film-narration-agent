"""Prepare display cues against verified audio and the project's CFR output clock."""
import math
import re
from fractions import Fraction
from functools import lru_cache

from film_checks import normalize
from handoff_tools import stamp

normalized_piece=lru_cache(maxsize=8192)(normalize)


def map_spoken_code(words, edits):
    """Group a documented spoken code into one timed written token.

    Only an exact normalized match is accepted. The group's outer word
    boundaries are retained; no individual letter timing is invented.
    """
    result = [dict(w) for w in words]
    for edit in edits:
        if edit.get('kind') != 'letter_code':
            continue
        if edit.get('source') != 'HGW XX/7' or edit.get('target') != 'H G W X X 七':
            raise ValueError('未知代号拼读映射')
        target = normalize(edit['target'])
        found = None
        for i in range(len(result)):
            combined = ''
            for j in range(i, len(result)):
                combined += normalize(result[j]['word'])
                if combined == target:
                    found = (i, j)
                    break
                if not target.startswith(combined):
                    break
            if found:
                break
        if found is None:
            continue  # Preserve the normal mismatch for manual correction.
        i, j = found
        group = result[i:j + 1]
        if float(group[0]['start']) >= float(group[-1]['end']):
            raise ValueError('代号整体词界无效，需校正')
        result[i:j + 1] = [dict(word=edit['source'], start=group[0]['start'],
                               end=group[-1]['end'],
                               probability=min(float(x.get('probability', 0)) for x in group))]
    return result


def map_written_code_as_spoken(words, edits):
    """Normalize ASR's digit spelling to the registered spoken form as one token."""
    result = [dict(w) for w in words]
    for edit in edits:
        if edit.get('kind') != 'letter_code':
            continue
        if edit.get('source') != 'HGW XX/7' or edit.get('target') != 'H G W X X 七':
            raise ValueError('未知代号拼读映射')
        target = normalize(edit['source'])
        for i in range(len(result)):
            combined = ''
            found = False
            for j in range(i, len(result)):
                combined += normalize(result[j]['word'])
                if combined == target:
                    group = result[i:j + 1]
                    if float(group[0]['start']) >= float(group[-1]['end']):
                        raise ValueError('代号整体词界无效，需校正')
                    result[i:j + 1] = [dict(word=edit['target'], start=group[0]['start'],
                                           end=group[-1]['end'],
                                           probability=min(float(x.get('probability', 0)) for x in group))]
                    found = True
                    break
                if not target.startswith(combined):
                    break
            if found:
                break
    return result


def coalesce_zero_duration(words):
    """Keep ambiguous zero-width tokens inside their adjacent timed span.

    No inner timestamp is invented: a group cannot be split at any internal
    character. A short pause before the token is included in the group; longer
    gaps or missing anchors remain errors for correction.
    """
    result, adjustments = [], []
    i = 0
    while i < len(words):
        word = dict(words[i])
        start, end = float(word['start']), float(word['end'])
        if end != start:
            result.append(word); i += 1; continue
        zeros = [word]; i += 1
        while i < len(words) and float(words[i]['start']) == start and float(words[i]['end']) == start:
            zeros.append(dict(words[i])); i += 1
        if not result or i >= len(words):
            raise ValueError('零时长词缺少两侧时间锚点，需校正')
        previous = result.pop(); following = dict(words[i]); i += 1
        if (start < float(previous['end'])-.001 or start-float(previous['end']) > .5
                or abs(float(following['start'])-start) > .001
                or float(previous['end']) <= float(previous['start'])
                or float(following['end']) <= float(following['start'])):
            raise ValueError('零时长词与相邻时间不连续，需校正')
        group = [previous, *zeros, following]
        result.append({'word': ''.join(str(x['word']) for x in group),
                       'start': previous['start'], 'end': following['end'],
                       'probability': min(float(x.get('probability',0)) for x in group),
                       'coalesced_zero_duration': True})
        adjustments.append({'tokens':[x['word'] for x in group],
                            'start':previous['start'],'end':following['end'],
                            'reason':'零时长词与相邻词合并；组内不推断边界'})
    return result, adjustments


def display(text):
    return text.strip().rstrip('，。,').strip()


def layout(text, words, width, max_lines, fits_pixels=lambda line: True, protected=()):
    """Use written punctuation for clause cuts and recognized word edges for wrapping."""
    spans = []
    cursor = 0
    for word in words:
        token = normalized_piece(word['word'])
        if token:
            spans.append((cursor, cursor + len(token), word))
            cursor += len(token)
    if ''.join(normalized_piece(w['word']) for _, _, w in spans) != normalize(text):
        raise ValueError('识别有增漏或替换，须按采用 WAV 校正')
    starts = {a: w for a, _, w in spans}
    ends = {b: w for _, b, w in spans}
    counts = [0]
    for char in text:
        counts.append(counts[-1] + len(normalized_piece(char)))
    if counts[-1] != cursor:
        raise ValueError('规范文本与识别位置不能一一映射')
    result = []
    protected_cuts={cut for term in protected if term
                    for match in re.finditer(re.escape(term),text)
                    for cut in range(match.start()+1,match.end())}

    def emit(left, right):
        line = display(text[left:right])
        if not line:
            return
        if counts[left] not in starts or counts[right] not in ends:
            raise ValueError('句界落在识别词内')
        def fits(value):
            return len(value)<=width and fits_pixels(value)
        if not fits(line):
            boundaries = [i for i in range(left+1, right)
                          if counts[i] in ends and counts[i] in starts and
                          i not in protected_cuts and text[i-1] not in '·・' and text[i] not in '·・']
            clauses = [i for i in boundaries if text[i-1] in '，,；;：:']
            if clauses:
                cut = min(clauses, key=lambda i: abs(i-left-width))
                # Keep a brief lead-in with its predicate whenever both fit in two lines.
                if len(display(text[left:cut])) > 3 or len(line) > width * max_lines:
                    emit(left, cut)
                    emit(cut, right)
                    return
            breaks = [i for i in boundaries if fits(text[left:i].strip()) and fits(display(text[i:right]))
                      and text[i] not in '，。！？；：,.!?' and text[i-1] not in '把被和与没不的在将']
            if max_lines < 2 or not breaks:
                raise ValueError('超宽且缺少可靠分句或换行位置')
            cut = min(breaks, key=lambda i: abs((i-left)-(right-i)))
            line = text[left:cut].strip() + '\n' + display(text[cut:right])
        result.append(dict(text=line, start=starts[counts[left]]['start'], end=ends[counts[right]]['end']))

    left = 0
    for match in re.finditer(r'[。！？!?]+[”’」』]*', text):
        emit(left, match.end())
        left = match.end()
    emit(left, len(text))
    return result


def snap(cues, event, fps, policy):
    at = Fraction(str(event['at']))
    duration = Fraction(str(event['duration']))
    result = []
    for index,cue in enumerate(cues):
        start, end = (Fraction(str(cue[k])) for k in ('start', 'end'))
        if not 0 <= start < end <= duration:
            raise ValueError('字词或校正时间超出事件')
        first, stop = (round((at+t)*fps) for t in (start,end))
        lines = cue['text'].splitlines()
        if (not lines or not all(line.strip() for line in lines) or '-->' in cue['text']
                or len(lines) > policy.get('max_lines',2)
                or max(map(len,lines)) > policy.get('max_line_chars',22)):
            raise ValueError('字幕排版超限或文本无效')
        minimum=math.ceil(Fraction(str(policy.get('min_cue_seconds',.1)))*fps)
        limit=Fraction(str(cues[index+1]['start'])) if index+1<len(cues) else duration
        if stop-first<minimum:
            stop=min(first+minimum,round((at+limit)*fps))
        if stop <= first or stop-first<minimum:
            raise ValueError('字幕对帧后短闪')
        if result and first < result[-1]['end_frame']:
            raise ValueError('字幕时间重叠')
        # SRT uses milliseconds. Floor so the intended frame already sees the cue.
        result.append(dict(unit_id=event['id'],text=cue['text'],start_frame=first,end_frame=stop,
                           start=math.floor(first*1000/fps)/1000,end=math.floor(stop*1000/fps)/1000))
    return result


def prepare(units, manifest, timeline, spec, recognize, corrections, root=None):
    from index_voice_common import validate_unit
    fps = Fraction(str(spec.get('fps','24000/1001')))
    policy = spec.get('subtitle_policy',{})
    fits_pixels=lambda line: True
    if policy.get('font_file'):
        from pathlib import Path
        from PIL import ImageFont
        font=ImageFont.truetype(str(Path(root or '.')/policy['font_file']),int(policy['font_pixels']))
        available=spec['size'][0]-2*policy['safe_margin_pixels']
        fits_pixels=lambda line: font.getlength(line)<=available
    events = timeline['events']
    previous_end=0
    for event in events:
        at,duration=event['at'],event['duration']
        if not (math.isfinite(at) and math.isfinite(duration) and at>=0 and duration>0 and at>=previous_end-.001):
            raise ValueError('时间线事件重叠或时长无效')
        previous_end=at+duration
    if len({e['id'] for e in events})!=len(events):
        raise ValueError('事件 ID 重复')
    ids = [u['id'] for u in units]
    rows = manifest['segments']
    if (fps <= 0 or fps > 1000 or timeline['manifest_sha256'] != stamp(manifest)
            or len(set(ids)) != len(ids) or ids != [r['id'] for r in rows]
            or ids != [e['id'] for e in events if e['kind']=='narration']):
        raise ValueError('帧率、时间线或语段清单不匹配')
    if set(corrections) - {e['id'] for e in events if e['kind'] != 'pause'}:
        raise ValueError('校正引用了未知或留白事件')
    inputs = {u['id']:(u,r) for u,r in zip(units,rows)}
    cues, issues, adjustments = [], [], []
    pending = []
    from pathlib import Path
    from external_final import validate
    from deferred_subtitle import automatic_narration, extract_source_subtitles, source_dialogue
    base = Path(root or '.')
    external = validate(spec,base)
    source_cues = None
    for event in events:
        key = event['id']
        if event['kind']=='pause':
            continue
        try:
            fix = corrections.get(key)
            if fix is not None and not fix.get('evidence','').strip():
                raise ValueError('校正缺少实际核对依据')
            if event['kind']=='original':
                if not fix and external and (spec.get('external_zh_subtitle') or spec.get('source_subtitle_index') is not None):
                    if spec.get('external_zh_subtitle'):
                        if source_cues is None:
                            from editorial_tools import canonical_cues
                            ext_path = (base/spec['external_zh_subtitle']).resolve()
                            if not ext_path.is_file():
                                raise ValueError('外挂简体中文字幕文件缺失')
                            source_cues = canonical_cues(ext_path)
                        raw_local = source_dialogue(source_cues, event)
                        local = []
                        max_chars = policy.get('max_line_chars', 22)
                        max_lines = policy.get('max_lines', 2)
                        for c in raw_local:
                            lines = [ln.strip() for ln in str(c['text']).replace('\r', '').splitlines() if ln.strip()]
                            zh_lines = [ln for ln in lines if any('\u4e00' <= ch <= '\u9fff' for ch in ln)]
                            txt = '\n'.join((zh_lines or lines)[:max_lines])
                            if '\n' not in txt and len(txt) > max_chars and max_lines >= 2:
                                split_at = None
                                for sep in (' ', '，', '。', '？', '！', '：', '、'):
                                    pos = txt.rfind(sep, 1, max_chars + 1)
                                    if pos > 0:
                                        split_at = pos + (0 if sep == ' ' else 1)
                                        break
                                if split_at is None:
                                    split_at = len(txt) // 2
                                txt = txt[:split_at].strip() + '\n' + txt[split_at:].strip()
                            s = max(0.0, float(c['start']))
                            e = min(float(event['duration']), float(c['end']))
                            if local and s < local[-1]['end']:
                                s = local[-1]['end']
                            if e - s >= policy.get('min_cue_seconds', 0.1) and txt:
                                local.append({'start': round(s, 3), 'end': round(e, 3), 'text': txt})
                    else:
                        if (base/event['source']).resolve() != (base/spec['source']).resolve():
                            raise ValueError('原声字幕与锁定片源不符')
                        if source_cues is None:
                            source_cues = extract_source_subtitles(base/spec['source'],spec['source_subtitle_index'])
                        local = source_dialogue(source_cues,event)
                    fix = {'event_sha256':stamp(event),'cues':local,'no_dialogue':not local}
                    if not local:
                        pending.append({'id':key,'status':'源字幕无对白—待抽听'})
                if not fix or fix.get('event_sha256') != stamp(event):
                    raise ValueError('请核对原声译文或标记无对白，绑定本事件')
                local = fix['cues']
                if not local and not fix.get('no_dialogue'):
                    raise ValueError('缺少原声译文')
            elif event['kind']=='narration':
                unit,row = inputs[key]
                validate_unit(unit)
                if (row['text'] != unit['text'] or not row.get('eligible') or
                        abs(row['duration_seconds']-event['duration'])>.03):
                    raise ValueError('采用文稿或配音清单失配')
                if fix is not None:
                    local = fix['cues']
                    if (fix.get('wav_sha256') != row['sha256'] or
                            normalize(''.join(c['text'] for c in local)) != normalize(unit['text'])):
                        raise ValueError('校正的 WAV 身份或字幕正文不符')
                else:
                    protected=list(policy.get('protected_terms',[]))
                    protected.extend(edit['source'] for edit in unit.get('pronunciation_edits',[]))
                    recognized = recognize(row)
                    try:
                        words = map_spoken_code(recognized, unit.get('pronunciation_edits', []))
                        words, grouped = coalesce_zero_duration(words)
                        adjustments.extend(dict(unit_id=key, **item) for item in grouped)
                        last = 0
                        for w in words:
                            if not (last <= w['start'] < w['end'] <= event['duration'] and
                                    .6 <= w.get('probability',0) <= 1):
                                raise ValueError(f"词「{w['word']}」局部 {w['start']}–{w['end']} 秒，时间或置信度需校正")
                            last = w['end']
                        local = layout(unit['text'],words,policy.get('max_line_chars',22),policy.get('max_lines',2),
                                       fits_pixels,protected)
                    except ValueError:
                        if not external:
                            raise
                        local = automatic_narration(unit,row,event,base,policy,fits_pixels)
                        pending.append({'id':key,'status':'自动对齐回退—待成片人工审看'})
            else:
                raise ValueError('未知时间线事件')
            if any(not fits_pixels(line) for c in local for line in c['text'].splitlines()):
                raise ValueError('字幕超出采用字号和安全区')
            aligned = snap(local,event,fps,policy)
            if aligned and cues and aligned[0]['start_frame'] < cues[-1]['end_frame']:
                raise ValueError('跨事件字幕重叠')
            cues.extend(aligned)
        except ValueError as exc:
            issues.append(dict(id=key,at=event['at'],duration=event['duration'],reason=str(exc),
                               event_sha256=stamp(event)))
    return dict(format='frame_subtitles_v1',fps=str(fps),policy=policy,size=spec.get('size',[960,540]),events_sha256=stamp(events),
                units_sha256=stamp(units),manifest_sha256=stamp(manifest),cues=cues,issues=issues,
                ready=bool(cues) and not issues,alignment_adjustments=adjustments,pending_review=pending,listening='待实际听看')


def check_mix_positions(spec, rooted, events):
    from production_tools import load
    path=spec.get('sound_policy',{}).get('plan')
    if not path:return
    tracks=[t for t in load(rooted(path))['tracks'] if t.get('role')=='narration']
    by_id={t['unit_id']:t for t in tracks}
    narration=[e for e in events if e['kind']=='narration']
    if len(tracks)!=len(by_id) or set(by_id)!={e['id'] for e in narration}:
        raise ValueError('实际混音与字幕事件的旁白覆盖不符')
    for e in narration:
        track=by_id[e['id']]
        if (abs(track['at']-e['at'])>.001 or abs(track['duration']-e['duration'])>.001
                or track.get('speed',1)!=1 or abs(track.get('in',0))>.001):
            raise ValueError('字幕事件与实际旁白入出点不符：'+e['id'])


def verify_export(spec, rooted, subtitle):
    from production_tools import load
    from render_support import stamp as timestamp
    report = load(rooted(str(spec['subtitle'])+'.alignment.json'))
    events = load(rooted(spec['original_sound_policy']['events']))
    check_mix_positions(spec,rooted,events)
    units = load(rooted(spec['narration_units']))
    manifest = load(rooted(spec['voice_manifest']))
    from deferred_subtitle import verify_authorization
    fixes = load(rooted(spec['subtitle_corrections'])) if spec.get('subtitle_corrections') else {}
    verify_authorization(spec, rooted('.'), units, events, fixes)
    fps = Fraction(str(spec.get('fps','24000/1001')))
    expected = dict(fps=str(fps), policy=spec['subtitle_policy'], size=spec.get('size',[960,540]), events_sha256=stamp(events),
                    units_sha256=stamp(units), manifest_sha256=stamp(manifest))
    if spec.get('subtitle_corrections'):
        expected['corrections_sha256']=stamp(load(rooted(spec['subtitle_corrections'])))
    if any(report.get(k)!=v for k,v in expected.items()):
        raise ValueError('字幕对帧报告与采用时间线、配音、文稿或配置失配')
    if report.get('format')!='frame_subtitles_v1' or not report.get('ready') or report.get('issues'):
        raise ValueError('字幕报告仍有未解决问题')
    expected_text='\n'.join(f"{i}\n{timestamp(c['start'])} --> {timestamp(c['end'])}\n{c['text']}\n"
                             for i,c in enumerate(report['cues'],1))
    if expected_text != subtitle.read_text(encoding='utf-8-sig'):
        raise ValueError('实际 SRT 与对帧报告不符')
    event_map = {e['id']:e for e in events}
    rendered = {}
    for cue in report['cues']:
        event = event_map[cue['unit_id']]
        a = Fraction(str(event['at']))
        b = a + Fraction(str(event['duration']))
        first, stop = cue['start_frame'], cue['end_frame']
        if (event['kind']=='pause' or not round(a*fps)<=first<stop<=round(b*fps) or
                any(cue[k]!=math.floor(n*1000/fps)/1000 for k,n in [('start',first),('end',stop)])):
            raise ValueError('字幕帧号、事件范围或 SRT 时刻不符')
        rendered.setdefault(event['id'],[]).append(cue['text'])
    for unit in units:
        if normalize(''.join(rendered.get(unit['id'],[]))) != normalize(unit['text']):
            raise ValueError('采用稿与实际字幕文字不符：'+unit['id'])


def publish(report, target):
    """Publish complete files without overwriting an adopted version; safe to resume."""
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from production_tools import build_srt, save
    if not report['ready'] or report['issues']:
        raise ValueError('有待校正区间，不能采用字幕')
    target.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        cues=Path(tmp)/'cues.json'
        srt=Path(tmp)/'display.srt'
        receipt=Path(tmp)/'alignment.json'
        save(cues,report['cues'])
        build_srt(cues,srt)
        save(receipt,report)
        pairs=[(receipt,Path(str(target)+'.alignment.json')),(srt,target)]
        for source,destination in pairs:
            if destination.exists() and source.read_bytes()!=destination.read_bytes():
                raise ValueError('字幕目标已存在且内容不同，请采用新版本路径：'+str(destination))
        for source,destination in pairs:
            try:
                os.link(source,destination)
            except FileExistsError:
                if source.read_bytes()!=destination.read_bytes():
                    raise ValueError('字幕输出已存在且内容不同，请采用新版本路径：'+str(destination))


def ensure_subtitles(spec, root):
    """Prepare the production input before the scene gate using the local ASR runtime."""
    import subprocess
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from production_tools import load, save
    from handoff_tools import write_new
    target=root/spec['subtitle']
    receipt=Path(str(target)+'.alignment.json')
    if target.exists() and receipt.exists():
        verify_export(spec,root.__truediv__,target)
        return
    config=load(root/spec['voice_config'])
    work=root/spec.get('work_directory',str(Path('work')/spec['episode']))
    work.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=work) as tmp:
        folder=Path(tmp)
        save(folder/'spec.json',spec)
        report_path=folder/'report.json'
        command=[str(root/config['python']),'-X','utf8','-B',str(Path(__file__).with_name('stage_assist.py')),
                 '--root',str(root),'subtitle-auto','--spec',str(folder/'spec.json'),
                 '--model',str(spec.get('asr_model') or config['asr_model']),'--cache',str(work/'字幕对齐缓存'),
                 '--output',str(report_path)]
        for option,key in [('--timeline','timeline_bundle'),('--corrections','subtitle_corrections')]:
            if spec.get(key):command.extend([option,str(spec[key])])
        completed=subprocess.run(command,capture_output=True,text=True,encoding='utf-8',errors='replace')
        if completed.returncode:
            if report_path.exists():
                report=load(report_path)
                diagnostic=work/('字幕检查-'+stamp(report)[:16]+'.json')
                write_new(diagnostic,report)
                raise ValueError(f'字幕尚未采用，定位信息见 {diagnostic}。{completed.stderr.strip()}')
            raise ValueError('自动字幕准备失败：'+completed.stderr.strip())
        verify_export(spec,root.__truediv__,target)
