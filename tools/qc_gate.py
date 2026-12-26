"""Versioned, content-bound admission for formal Film operations."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(__file__).with_name("qc_config.yaml")
# JSON syntax is valid YAML 1.2 and readable by the isolated TTS interpreter.
def config():
    text = CONFIG.read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        import yaml
        return yaml.safe_load(text)


# Direct predecessors only. The raw master is separate from its normalized derivative.
GATES = {
    "script": ((), ("SCRIPT.LOCK","TXT.LENGTH","TXT.FORBIDDEN")),
    "opener": (("script",), ("VOICE.OPENER",)),
    "check_audio": (("opener",), ("VOICE.ASR","VOICE.WAV","VOICE.CRITICAL_TOKEN","VOICE.RATE")),
    "mix_plan": (("check_audio",), ("MIX.PLAN",)),
    "raw_mix": (("mix_plan",), ("MIX.MASTER",)),
    "master": (("raw_mix",), ("MIX.MASTER",)),
    "nle_subtitles": (("master",), ("SUB.TIMELINE","SUB.BURN_LAYOUT")),
    "check_edl": (("master",), ("EDL.CHECK","ORIGINAL.BUDGET")),
    "render": (("check_edl",), ("VIDEO.RENDER",)),
    "check_video": (("render",), ("VIDEO.FINAL","VIDEO.FRAME_COVERAGE","VIDEO.BLACK","VIDEO.FREEZE","AUDIO.SILENCE","AUDIO.LOUDNESS","AV.DURATION","EDL.REPLAY","SUB.BURN_LAYOUT")),
    "check_srt": (("render",), ("SUB.TIMELINE","SUB.BURN_LAYOUT")),
    "final_qc": (("check_video","check_srt"), ("VIDEO.FINAL","SUB.TIMELINE")),
    "bind": (("final_qc",), ("PACKAGE.BIND",)),
    "delivery": (("bind",), ("PUBLISH.READY",)),
}

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def stamp(value):
    data=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()

def digest(path):
    from media_digest import sha256
    return sha256(path)

def atomic(path, text):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        tmp.write_text(text,encoding="utf-8")
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def normalize(root, path):
    return (Path(root)/Path(str(path).replace("\\","/"))).resolve()

def fingerprints(gate):
    rules=config()["rules"]
    selected={key:rules[key] for key in GATES[gate][1]}
    return stamp(selected),stamp([gate,1,{k:v["version"] for k,v in selected.items()}])

def policy(spec,gate,root):
    keys={"script":("editorial_policy","film_review_required","script_constraints","user_review_override"),"opener":("mode",),
          "mix_plan":("sound_policy","original_sound_policy"),"check_edl":("sync_policy","size","fps","subtitle_policy","user_ending_override"),
          "render":("size","fps","burn_subtitles","badge","render_strategy","encoding","delivery_target","render_revisions"),
          "check_video":("size","fps","sync_policy","delivery_target","subtitle_policy"),"check_srt":("fps","subtitle_policy"),
          "nle_subtitles":("fps","subtitle_policy","size")}
    values={k:spec.get(k) for k in keys.get(gate,())}
    from film_impl.modes import is_external_final
    if gate in ('check_edl','check_video') and is_external_final(spec):
        values['external_visual_policy']=external_visual_policy(spec,Path(root))
    if gate=='check_audio' and spec.get('deferred_proper_noun_spot_check'):
        values['deferred_proper_noun_spot_check']=spec['deferred_proper_noun_spot_check']
    if gate=='mix_plan' and spec.get('music_clearance_policy'):
        values['music_clearance_policy']=spec['music_clearance_policy']; values['editorial_mode']=spec.get('editorial_mode')
    if gate=='script' and is_external_final(spec):
        values['editorial_mode']=spec['editorial_mode']; values['external_locked']=spec.get('external_locked')
    if gate=="script" and spec.get("editorial_policy",{}).get("review_session"):
        session=normalize(root,spec["editorial_policy"]["review_session"])/"state.json"
        if session.is_file() and read(session).get("middle_hook_version"):
            values["middle_hook_rule"]=config()["rules"]["SCRIPT.MIDDLE_HOOK"]
    if gate=="render" and spec.get("burn_subtitles"):
        from qc_subtitles import style
        values["burn_style"]=style(spec,root)
    if gate in ("check_video","check_srt") and spec.get("delivery"):
        delivery=read(normalize(root,spec["delivery"]))
        values["media"]={k:delivery.get(k) for k in ("size","duration","fps","waivers","audio_sample_rate","audio_channels","video_codec","audio_codec","validate_pts","qc_engine","loudness")}
    if gate=="check_video" and spec.get("workflow_policy",{}).get("version")==2:
        values["music_rule"]=config()["rules"]["AUDIO.MUSIC"]
        values["sound_policy"]=spec.get("sound_policy")
    if gate=="check_video" and spec.get("mosaic_reference"):
        values["mosaic_reference"]=spec["mosaic_reference"]
    return stamp(values)

def scope(spec,root):
    episode=spec.get("episode")
    if not episode or not spec.get("output_video"):raise ValueError("缺少期号、同版输出路径或流水线")
    video=normalize(root,spec["output_video"])
    profile="formal" if spec.get("delivery_kind")=="final" else "preview"
    record=normalize(root,spec.get("record_directory") or spec["episode_directory"])
    return (record/"质检凭据"/stamp([episode,profile,os.path.normcase(str(video))])[:24],
            dict(schema_version=1,episode_id=episode,revision=video.stem,profile=profile))

def paths(spec,root,gate):
    """Live bindings are derived again at admission, including per-unit WAVs."""
    fields={"script":("script","nodes","blind_review","narration_units"),"opener":("opener_review","voice_config"),
        "check_audio":("voice_manifest",),"mix_plan":(),"raw_mix":(),"master":("mix",),
        "nle_subtitles":("subtitle","edl","mix"),"check_edl":("edl","scene_review","subtitle","mix"),"render":("output_video","output_srt","subtitle"),
        "check_video":("output_video","output_srt"),"check_srt":("output_srt","output_video"),
        "final_qc":("output_video","output_srt"),"bind":("delivery",),"delivery":("delivery",)}
    skip_review = False
    if gate == 'script' and spec.get('user_review_override'):
        from user_review_override import review_skipped
        skip_review = review_skipped(spec, root)
    from external_final import enabled, validate
    external=gate=='script' and enabled(spec)
    if external: validate(spec,root)
    result={k:normalize(root,spec[k]) for k in fields[gate] if not ((skip_review or external) and k == 'blind_review')}
    if gate=="script":
        ep=spec.get("editorial_policy",{})
        if external:
            result['external_decisions']=normalize(root,spec.get('record_directory') or spec['episode_directory'])/'决策记录.json'
            if spec['external_locked'].get('editorial_spec'):
                result['editorial_spec']=normalize(root,spec['external_locked']['editorial_spec'])
        elif ep.get("input"):result["editorial"]=normalize(root,ep["input"])
        if external: pass
        elif skip_review:
            override = spec['user_review_override']
            result['review_override'] = normalize(root, override['path'])
            result['review_override_source'] = normalize(root, read(result['review_override'])['source'])
        elif ep.get("review_session"):result["blind_state"]=normalize(root,ep["review_session"])/"state.json"
    if gate=="script" and "blind_state" in result:
        state=read(result["blind_state"])
        for group in ("materials","judgments","rechecks"):
            for i,row in enumerate(state.get(group,[])):result[f"{group}.{i}"]=normalize(root,row["path"])
    if gate=="opener":
        trial=read(result["opener_review"])
        for key in ("video","srt","plan"):
            if trial.get(key):result["trial."+key]=normalize(root,trial[key])
        for i,path in enumerate(sorted(trial.get("inputs",{}))):result[f"trial.input.{i}"]=normalize(root,path)
        if trial.get("music_check"):
            result["trial.music_check"]=normalize(root,trial["music_check"]["path"])
    if gate=="check_audio":
        if spec.get("voice_smoke_receipt"):
            result["voice_smoke_receipt"]=normalize(root,spec["voice_smoke_receipt"])
        if spec.get('deferred_proper_noun_spot_check'):
            policy=spec['deferred_proper_noun_spot_check']
            result['proper_noun_vocabulary']=normalize(root,policy['vocabulary_path'])
            result['proper_noun_authorization']=normalize(root,policy['authorization_path'])
            record=normalize(root,spec.get('record_directory') or spec['episode_directory'])
            result['proper_noun_listening_queue']=record/'待人工抽听清单-人名.json'
        for row in read(result["voice_manifest"])["segments"]:
            result["wav."+row["id"]]=normalize(root,row["file"])
    if gate=="mix_plan":
        if spec.get('external_music_plan'):
            result['external_music_plan']=normalize(root,spec['external_music_plan'])
        plan=normalize(root,spec["sound_policy"]["plan"])
        result["plan"]=plan
        for i,t in enumerate(read(plan)["tracks"]):
            result[f"track.{i}"]=normalize(root,t["file"])
            if t.get("license",{}).get("evidence"):result[f"license.{i}"]=normalize(root,t["license"]["evidence"])
    if gate in ("check_video","delivery"):
        record=normalize(root,spec.get("record_directory") or spec["episode_directory"])
        for kind,path in spec.get("qc_specialist_reports",{}).items():result["specialist."+kind]=normalize(root,path)
        registry=record/"反馈来源.json"
        if registry.exists():result["feedback_register"]=registry
        for k in ("scene_review","closure_record"):
            if spec.get(k):result[k]=normalize(root,spec[k])
        for parent,key in (("original_sound_policy","events"),("workflow_policy","warning_resolutions")):
            path=spec.get(parent,{}).get(key)
            if path and (parent!="workflow_policy" or gate=="delivery"):result[parent+"."+key]=normalize(root,path)
    if gate=="check_video" and spec.get("workflow_policy",{}).get("version")==2:
        result["music_plan"]=normalize(root,spec["sound_policy"]["plan"])
        result["music_master"]=normalize(root,spec["mix"])
    if gate=="check_video" and spec.get("mosaic_reference"):
        result["mosaic_reference"]=normalize(root,spec["mosaic_reference"]["path"])
        for module in ("mosaic_reference.py","frame_coverage.py"):
            result[module]=Path(__file__).with_name(module)
    if gate=="delivery" and spec.get("packaging_policy"):
        result["packaging_policy.input"]=normalize(root,spec["packaging_policy"]["input"])
    if gate=="bind" and spec.get("packaging_policy"):
        result["packaging_policy.input"]=normalize(root,spec["packaging_policy"]["input"])
        pack=read(result["packaging_policy.input"])
        for i,cover in enumerate(pack["covers"]):
            result[f"package.cover.{i}"]=normalize(root,cover["path"])
            for ref in ("series_reference","layout_reference"):
                if cover.get(ref,{}).get("path"):result[f"package.cover.{i}.{ref}"]=normalize(root,cover[ref]["path"])
        result["package.adopted_copy"]=normalize(root,pack["copy_file"])
    if gate=="nle_subtitles":
        for i,shot in enumerate(read(result["edl"])):
            result[f"source.{i}"]=normalize(root,shot["source"])
        result["font"]=normalize(root,spec.get("subtitle_policy",{}).get("font_file",config()["rules"]["SUB.BURN_LAYOUT"]["font_file"]))
    if gate=="check_edl":
        if spec.get('user_ending_override'):
            from user_review_override import authorized_ending
            authorized_ending(spec, root)
            result['ending_override'] = normalize(root, spec['user_ending_override']['path'])
            result['ending_override_source'] = normalize(root, read(result['ending_override'])['source'])
        for i,shot in enumerate(read(result["edl"])):
            result[f"source.{i}"]=normalize(root,shot["source"])
    if gate in ("render","check_video","check_srt") and spec.get("burn_subtitles"):
        result["font"]=normalize(root,spec.get("subtitle_policy",{}).get("font_file",config()["rules"]["SUB.BURN_LAYOUT"]["font_file"]))
    if gate=="render" and spec.get("badge",{}).get("file"):result["badge"]=normalize(root,spec["badge"]["file"])
    if gate in ("bind","delivery"):
        for role,entries in read(result["delivery"])["bindings"].items():
            for i,item in enumerate(entries if isinstance(entries,list) else [entries]):
                result[f"{role}.{i}"]=normalize(root,item["path"])
    return result

def _bindings(files,cache):
    result=[]
    for role,path in sorted(files.items()):
        path=Path(path).resolve()
        if path not in cache:cache[path]=digest(path)
        result.append(dict(role=role,path=path.as_posix(),sha256=cache[path]))
    return result

def receipt_inputs(gate, receipt, folder):
    """Split legacy signed inputs without rewriting or reissuing media evidence."""
    inputs=receipt["inputs"]
    def packaging(role):
        return role in ("packaging_policy.input","adopted_copy") or role.startswith("cover.")
    if gate=="check_video":
        return [row for row in inputs if not packaging(row["role"])]
    if gate=="bind" and not any(row["role"]=="packaging_policy.input" for row in inputs):
        # The verified final_qc parent already authenticates this video receipt.
        old=read(folder/"check_video.json")
        if old.pop("receipt_id")!=stamp(old):
            raise ValueError("旧版包装凭据内容变化")
        extra=[{**row,"role":row["role"] if row["role"]=="packaging_policy.input"
                else "package."+row["role"]} for row in old["inputs"] if packaging(row["role"])]
        return sorted(inputs+extra,key=lambda row:row["role"])
    return inputs

def verify(spec,root,gate,seen=None,hashes=None):
    seen={} if seen is None else seen
    hashes={} if hashes is None else hashes
    if gate in seen:return seen[gate]
    folder,identity=scope(spec,root)
    try:
        receipt=read(folder/(gate+".json"))
        proof=receipt.pop("receipt_id")
        if proof!=stamp(receipt):raise ValueError("凭据内容变化")
        rules,logic=fingerprints(gate)
        wanted={**identity,"gate_id":gate,"admission":"PASS","ruleset_hash":rules,
                "implementation_hash":logic,"policy_hash":policy(spec,gate,root)}
        if any(receipt.get(k)!=v for k,v in wanted.items()):raise ValueError("期号、版本、规则或状态不符")
        parents=[verify(spec,root,k,seen,hashes) for k in GATES[gate][0]]
        current=paths(spec,root,gate)
        for entry in receipt["outputs"]:current["output."+entry["role"]]=Path(entry["path"])
        if (parents!=receipt["upstream_receipts"] or
            _bindings(current,hashes)!=receipt_inputs(gate,receipt,folder) or
            digest(folder/receipt["report_file"])!=receipt["report_sha256"]):
            raise ValueError("上游、产物或报告已变化")
        seen[gate]=proof
        return proof
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise ValueError(f"{gate} 缺少有效同版 PASS：{exc}") from exc

def block(spec,root,gate,reason):
    if gate not in GATES:return
    folder,identity=scope(spec,root)
    atomic(folder/(gate+".json"),json.dumps({**identity,"gate_id":gate,"admission":"BLOCKED","reason":str(reason)},ensure_ascii=False))

def require(spec,root,gate):
    locked = spec.get('external_locked', {})
    if gate in ('check_edl','render','check_video','final_qc','bind','delivery') and locked.get('editorial_spec'):
        from external_final import validate
        if validate(spec,root):
            from content_safety import check_edl, verify_delivery_review
            shots = read(normalize(root,spec['edl']))
            check_edl(shots,read(normalize(root,locked['editorial_spec'])))
            if gate in ('bind','delivery'):
                verify_delivery_review(spec,root,shots)
    seen={}; hashes={}
    return [verify(spec,root,k,seen,hashes) for k in GATES[gate][0]]

def issue(spec,root,gate,rows,outputs=None):
    if not rows or any(r.get("status") not in ("pass","warning") or r.get("evidence") in ("",None) for r in rows):
        raise ValueError(f"{gate} 缺少通过证据")
    folder,identity=scope(spec,root)
    parents=require(spec,root,gate)
    files=paths(spec,root,gate); hashes={}
    outputs=_bindings(outputs or {},hashes)
    for out in outputs:files["output."+out["role"]]=Path(out["path"])
    report=json.dumps(rows,ensure_ascii=False,indent=2,allow_nan=False)
    report_hash=hashlib.sha256(report.replace("\n",os.linesep).encode()).hexdigest()
    name=gate+"-"+stamp(rows)[:24]+".report.json"
    if not (folder/name).is_file() or digest(folder/name)!=report_hash:atomic(folder/name,report)
    rules,logic=fingerprints(gate)
    receipt=dict(**identity,gate_id=gate,inputs=_bindings(files,hashes),outputs=outputs,upstream_receipts=parents,
        report_file=name,report_sha256=digest(folder/name),policy_hash=policy(spec,gate,root),ruleset_hash=rules,
        implementation_hash=logic,technical_status="WARN" if any(r["status"]=="warning" for r in rows) else "PASS",admission="PASS")
    dest=folder/(gate+".json")
    if dest.is_file():
        old=read(dest)
        if all(old.get(k)==v for k,v in receipt.items()) and old.get("receipt_id")==stamp({k:v for k,v in old.items() if k!="receipt_id"}):
            return old["receipt_id"]
    receipt["issued_at"]=datetime.now(timezone.utc).isoformat()
    receipt["receipt_id"]=stamp(receipt)
    atomic(dest,json.dumps(receipt,ensure_ascii=False,indent=2))
    return receipt["receipt_id"]

def pipeline_for(path=None):
    explicit=os.environ.get("FILM_QC_PIPELINE")
    if explicit:return read(explicit)
    if path:
        for folder in (Path(path).resolve().parent,*Path(path).resolve().parents):
            for candidate in (folder/"流水线.json",folder/"制作记录"/"流水线.json"):
                if candidate.is_file():return read(candidate)
            if folder==ROOT:break
    raise ValueError("正式操作需要同版流水线，设置 FILM_QC_PIPELINE 或使用当期流水线目录")

def scratch(*paths):
    roots=[ROOT/"work"/"qc-drafts",ROOT/"work"/"voice-smoke",ROOT/"work"/"tool-validation",Path(tempfile.gettempdir()).resolve()]
    return all(any(Path(p).resolve().is_relative_to(r) for r in roots) for p in paths)

def stage_enabled(spec):
    return not spec.get("regression_video") and (formal(spec) or spec.get("workflow_policy",{}).get("version")==2)

def admit_mix(plan_path,output,normalize_only=False,draft=False,spec=None):
    if draft:
        if not scratch(output):raise ValueError('草稿母带只能写入独立临时区')
        return None
    spec=spec or pipeline_for(plan_path)
    wanted=normalize(ROOT,spec["mix"]); raw=normalize(ROOT,spec.get("raw_mix",spec["mix"]))
    if (normalize_only and (Path(plan_path).resolve()!=raw or Path(output).resolve()!=wanted)) or (not normalize_only and
            (normalize(ROOT,spec["sound_policy"]["plan"])!=Path(plan_path).resolve() or Path(output).resolve()!=raw)):
        raise ValueError("混音输入或输出未绑定当期流水线")
    if normalize_only:
        verify(spec,ROOT,"raw_mix")
    else:
        verify(spec,ROOT,"check_audio")
        from workflow_checks import sound_check
        report=sound_check(spec,ROOT)
        if report.get("result")!="pass":raise ValueError("混音方案未通过："+str(report["issues"]))
        issue(spec,ROOT,"mix_plan",[dict(status="pass",evidence=report)])
    return spec

def finish_mix(spec,output,normalized=False):
    if spec is None:return
    row=[dict(status="pass",evidence=read(str(output)+".receipt.json"))]
    if not normalized:issue(spec,ROOT,"raw_mix",row,{"raw":output})
    if normalize(ROOT,spec["mix"])==Path(output).resolve():issue(spec,ROOT,"master",row)

def ensure_master(spec,root):
    from production_tools import build_mix,normalize_mix
    from workflow_checks import sound_check
    try:
        verify(spec,root,"master")
        return
    except ValueError:pass
    verify(spec,root,"check_audio")
    plan=normalize(root,spec["sound_policy"]["plan"])
    raw=normalize(root,spec.get("raw_mix",spec["mix"]));master=normalize(root,spec["mix"])
    if not raw.is_file():build_mix(plan,raw,pipeline=spec)
    else:
        report=sound_check(spec,root)
        prior=read(str(raw)+".receipt.json")
        tracks=read(plan)["tracks"]
        expected=[digest(normalize(root,t["file"])) for t in tracks]
        actual=[s.get("sha256") for s in prior.get("input_sources",[])]
        if (report.get("result")!="pass" or prior.get("operation")!="ffmpeg.mix" or
            prior.get("plan_sha256")!=digest(plan) or prior.get("master_sha256")!=digest(raw) or expected!=actual):
            raise ValueError("已有母带缺少同输入制作证据，须在新版本重建母带")
        issue(spec,root,"mix_plan",[dict(status="pass",evidence=report)])
        finish_mix(spec,raw)
    if raw!=master:
        if not master.is_file():normalize_mix(raw,master,pipeline=spec)
        else:
            r=read(str(master)+".receipt.json")
            if (r.get("operation")!="ffmpeg.mix+loudnorm" or r.get("raw_master_sha256")!=digest(raw)
                or r.get("master_sha256")!=digest(master) or r.get("plan_sha256")!=digest(plan)):
                raise ValueError("采用母带缺少同版归一化凭据")
            finish_mix(spec,master,True)
    verify(spec,root,"master")

def voice_scope(config_file,units,script,output,manifest,work,draft=False):
    if draft or os.environ.get('FILM_VOICE_DRAFT')=='1':
        if not scratch(output,manifest,work):raise ValueError('试配输出越出草稿范围')
        rows=read(units)
        limits=config()["profiles"]["draft"]
        if not 1<=len(rows)<=limits["voice_max_units"] or sum(len(r['text']) for r in rows)>limits["voice_max_chars"]:raise ValueError('试配超出短段范围')
        return
    spec=pipeline_for(manifest)
    for key,path in zip(("voice_config","narration_units","script","voice_output","voice_manifest"),(config_file,units,script,output,manifest)):
        if normalize(ROOT,spec[key])!=Path(path).resolve():raise ValueError("配音参数与同版流水线不符："+key)
    if not Path(work).resolve().is_relative_to(normalize(ROOT,Path("work")/spec["episode"])):raise ValueError("正式配音临时目录须属于本期 work")
    verify(spec,ROOT,"opener")
    return spec

def external_visual_policy(spec,root):
    from external_final import validate
    bound=spec.get('external_locked',{}).get('editorial_spec')
    if not validate(spec,root):
        return {}
    beats={b['id']:b for b in read(root/bound)['beats']} if bound else {}
    event_path=spec.get('original_sound_policy',{}).get('events')
    intervals=[]
    for event in read(root/event_path) if event_path else []:
        beat=beats.get(event.get('beat_id') or event['id'],{})
        marks=[key for key in ('soft_visual','hold_shot','redline_silence') if beat.get(key) is True]
        if marks:
            intervals.append(dict(start=event['at'],end=event['at']+event['duration'],marks=marks,event_id=event['id']))
    return dict(external_visual_review=True,external_visual_intervals=intervals)


def formal(spec):
    return spec.get("delivery_kind")=="final"

def delivery_scope(path,root,gate,spec=None):
    spec=spec or pipeline_for(path)
    if not formal(spec) or normalize(root,spec["delivery"])!=Path(path).resolve():raise ValueError("正式交付与流水线不符")
    if gate=="delivery" and not config()["profiles"]["formal"]["can_publish"]:raise ValueError("本地配置未开放正式发布计划")
    verify(spec,root,gate)
    return spec
