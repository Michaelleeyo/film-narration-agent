"""One technical verdict and a lossless index of specialist review evidence."""
from datetime import datetime,timezone
import json
from pathlib import Path
import uuid
from qc_gate import atomic,read,stamp,config,scope,digest

SPECIAL=("原声音画同步检查.json","专项待审范围.json","实际听看状态.json","声音检查.json","包装检查.json","句尾短音候选.json","旁白连听.json","流程完成检查.json","写稿检查.json")

def collect(data):
    def walk(v,p):
        if isinstance(v,list):
            for i,node in enumerate(v):yield from walk(node,f"{p}/{i}")
        elif isinstance(v,dict):
            for k,node in v.items():
                where=f"{p}/{k}"
                if k in ("review_required","pending","special_pending","candidates","glossary_queue") and isinstance(node,list):
                    for i,row in enumerate(node):
                        if not isinstance(row,dict) or row.get("listening_status")!="verified":yield f"{where}/{i}",row
                elif k in ("status","result","listening_status","actual_listening","listening") and isinstance(node,str) and node in ("pending_review","pending","unchecked","待实际听看"):
                    yield where,{key:value for key,value in v.items() if key not in ("segments","candidates","review_required")}
                else:yield from walk(node,where)
    return walk(data,"")

def build(spec,root,folder,stages,extra=(),write_to=None):
    folder=Path(folder);root=Path(root);findings=[];pending={};ledger={};covered=None
    def add(source,pointer,evidence):
        key=stamp(evidence)
        entry=pending.setdefault(key,dict(id=key,evidence=evidence,provenance=[]))
        entry["provenance"].append(dict(source=source,pointer=pointer))
        ledger.setdefault(source,[]).append(key)
    states={};source_reports={}
    for stage,rows in stages.items():
        states[stage]=[r.get("status") for r in rows]
        for i,r in enumerate(rows):
            name=r.get("check",stage);status=r.get("status","unchecked");evidence=r.get("evidence")
            for pointer,entry in collect(evidence):add(stage,f"/{i}/evidence"+pointer,entry)
            if name=="VIDEO.FRAME_COVERAGE":covered=evidence
            if status=="pass":continue
            disposition=evidence.get("disposition","OPEN") if isinstance(evidence,dict) else "OPEN"
            f=dict(rule_id=name,stage=stage,location=r.get("location"),severity="BLOCKER" if status in ("fail","unchecked") else "WARN",
                   disposition=disposition,reason=evidence,suggestion=r.get("advice"))
            findings.append(f)
            if status=="warning" and disposition!="WAIVED":add(stage,str(i),f)
    sources={name:folder/name for name in SPECIAL}
    registered=spec.get("qc_specialist_reports",{})
    sources.update({key:root/path for key,path in registered.items()})
    for filename,path in sources.items():
        if path.is_file():
            data=read(path);source_reports[filename]=dict(path=str(path),sha256=digest(path))
            for pointer,evidence in collect(data):add(filename,pointer,evidence)
        elif filename in registered:
            findings.append(dict(rule_id="GATE.SPECIALIST",severity="BLOCKER",disposition="OPEN",reason="缺少已登记专项报告 "+str(path)))
    findings.extend(extra)
    if spec.get("delivery_kind")=="final" and not (folder/"实际听看状态.json").is_file():
        add("实际听看状态","/status",dict(status="pending",reason="尚无本版实际带声复看证据"))
    failed=any(f["severity"]=="BLOCKER" and f["disposition"]=="OPEN" for f in findings)
    receipts={};scope_dir,_=scope(spec,root)
    for gate in stages:
        path=scope_dir/(gate+".json")
        if path.is_file():receipts[gate]=read(path).get("receipt_id")
    listening_path=folder/"实际听看状态.json"
    listening=read(listening_path) if listening_path.is_file() else {}
    verified=(listening.get("status")=="performed" and all(listening.get(k) for k in ("with_audio","normal_speed","reviewer","ranges","evidence")) and (root/spec["output_video"]).is_file() and listening.get("video_sha256")==digest(root/spec["output_video"]))
    report=dict(schema_version=1,run_id=uuid.uuid4().hex,at=datetime.now(timezone.utc).isoformat(),
        episode_id=spec["episode"],revision=Path(spec["output_video"]).stem,profile="formal" if spec.get("delivery_kind")=="final" else "preview",
        effective_config_hash=stamp(config()),technical_status="FAIL" if failed else "WARN" if findings else "PASS",
        admission="BLOCKED" if failed else "PASS",review_status="PENDING" if pending else "VERIFIED" if verified else "NOT_REQUIRED",
        inputs={k:dict(path=str((root/spec[k]).resolve()),sha256=digest(root/spec[k])) for k in ("output_video","output_srt") if spec.get(k) and (root/spec[k]).is_file()},
        upstream_receipts=receipts,stages=states,findings=findings,review_required=list(pending.values()),
        review_source_index=ledger,source_reports=source_reports,waivers=[f for f in findings if f["disposition"]=="WAIVED"],frame_coverage=covered,
        next_actions=[f.get("suggestion") or f["rule_id"] for f in findings if f["disposition"]=="OPEN"])
    dest=Path(write_to or folder)
    lines=["# 质检报告","",f"{report['episode_id']} · {report['revision']} · 技术 {report['technical_status']} · 门禁 {report['admission']} · 听看 {report['review_status']}",
           "",f"运行编号 {report['run_id']}","","## 技术问题及豁免",""]
    lines.extend("- "+json.dumps(f,ensure_ascii=False) for f in findings)
    if not findings:lines.append("本次检查范围内未发现技术问题。")
    lines+=["","## 待实际听看",""]
    lines.extend("- "+json.dumps(e,ensure_ascii=False) for e in pending.values())
    if not pending:lines.append("本次检查未登记待审项。")
    if covered:lines+=["","## 全帧覆盖","",json.dumps(covered,ensure_ascii=False)]
    atomic(dest/"qc_report.md","\n".join(lines)+"\n")
    atomic(dest/"qc_report.json",json.dumps(report,ensure_ascii=False,indent=2))
    return report
