"""Audit an existing candidate or inspect a legacy manifest, without producing media."""
from pathlib import Path
from types import SimpleNamespace
import json
from qc_gate import atomic,digest,normalize,read,stamp,verify

def seal_final(spec,root,folder):
    from qc_report import build
    from qc_gate import require,issue,scope
    folder=Path(folder);require(spec,root,"final_qc")
    store,_=scope(spec,root)
    rows={s:read(store/read(store/(s+".json"))["report_file"]) for s in ("check_video","check_srt")}
    verdict=build(spec,root,folder,rows)
    coverage=verdict["frame_coverage"]
    if (verdict["admission"]!="PASS" or not coverage or not coverage["expected_frames"]
        or coverage["missing"] or coverage["mismatches"] or coverage.get("error")):
        raise ValueError("终检缺少完整同版覆盖或有未解决问题")
    evidence={k:verdict[k] for k in ("inputs","frame_coverage","review_required","waivers")}
    issue(spec,root,"final_qc",[dict(status="warning" if verdict["technical_status"]=="WARN" else "pass",evidence=evidence)])

def archive(path,root,out=None):
    path=Path(path).resolve()
    data=read(path)
    identity=digest(path)
    report=dict(schema_version=1,profile="archive",admission="NOT_REQUESTED",technical_status="NOT_RUN",
                review_status="NOT_ASSESSED",manifest=str(path),manifest_sha256=identity,
                delivery_id=data.get("delivery_id",data.get("version")),available_fields=sorted(data),
                findings=[],review_required=[],waivers=[],scope="读取历史清单及原字段，本次未作技术验收")
    folder=Path(out or Path(root)/"work"/"qc-archive"/identity[:16]).resolve()
    if folder.is_relative_to(Path(root)/"影片制作"):raise ValueError("历史核查报告须写至独立目录")
    atomic(folder/"qc_report.md","# 历史清单核查\n\n"+report["scope"]+"\n\n"+str(path)+"\n\nSHA-256 "+identity+"\n")
    atomic(folder/"qc_report.json",json.dumps(report,ensure_ascii=False,indent=2))
    return report

def audit(path,root,profile="formal",out=None):
    import film
    from qc_report import build
    from qc_gate import formal
    from film_checks import item
    from feedback_checks import stage_check
    from original_sync_checks import audit as sync_audit
    if profile=="archive":return archive(path,root,out)
    spec=read(path);root=Path(root)
    if "episode_directory" not in spec:raise ValueError("正式质检需提供流水线，历史清单使用 --profile archive")
    if profile!=("formal" if formal(spec) else "preview"):raise ValueError("命令用途与流水线不符")
    record=normalize(root,spec.get("record_directory") or spec["episode_directory"])
    folder=Path(out or (record/"独立质检")).resolve()
    if folder==record:raise ValueError("独立质检的报告目录不得覆盖制作凭据")
    folder.mkdir(parents=True,exist_ok=True)
    video=normalize(root,spec["output_video"]);sub=normalize(root,spec["output_srt"])
    stages={}
    def attempt(stage,fn):
        try:
            result=fn()
            if not result:raise ValueError("缺少必要检查结果")
            stages[stage]=result
        except (ValueError,TypeError,OSError,KeyError,RuntimeError,film.Blocked) as exc:
            stages[stage]=[item(stage,"fail",video,str(exc))]
    if formal(spec):
        attempt("render_receipt",lambda:[item("GATE.RENDER","pass",video,verify(spec,root,"render"))])
    for name in ("check_video","check_srt"):
        attempt(name,lambda:film.run_stage(name,spec,SimpleNamespace(folder=folder),video,sub))
    def specialists():
        if spec.get("workflow_policy",{}).get("feedback_checks")!=1 or not spec.get("sync_policy",{}).get("enabled"):
            raise ValueError("缺少正式反馈及同期声检查配置")
        sync=sync_audit(spec,root,final=True)
        atomic(folder/"原声音画同步检查.json",json.dumps(sync,ensure_ascii=False))
        pending=stage_check(spec,root,"check_video")
        atomic(folder/"专项待审范围.json",json.dumps(dict(video_sha256=digest(video),pending=pending),ensure_ascii=False))
        return [item("SYNC.ORIGINAL","fail" if sync["issues"] else "pass",video,sync)]
    if formal(spec):attempt("专项",specialists)
    # Only import listening records bound to these delivered bytes.
    listening=record/"实际听看状态.json";bound=read(listening) if listening.exists() else {}
    if not (video.exists() and bound.get("video_sha256")==digest(video)):
        bound=dict(status="pending",reason="未提供绑定该交付版的带声复看记录")
    atomic(folder/"实际听看状态.json",json.dumps(bound,ensure_ascii=False))
    report=build(spec,root,folder,stages)
    if formal(spec) and report["admission"]=="BLOCKED":
        from qc_gate import block
        block(spec,root,"final_qc","独立终检发现未解决问题，见 "+str(folder/"qc_report.json"))
    return report
