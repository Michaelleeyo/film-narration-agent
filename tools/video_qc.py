"""Validate an exported MP4 and its SRT using the pinned qc-skill engine."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
from pathlib import Path
import re
import subprocess
import sys

import film_checks as qa


VENDOR = Path(__file__).resolve().parent / "vendor" / "qc-skill"
STATUS = {"PASS": "pass", "WARN": "warning", "FAIL": "fail", "UNKNOWN": "unchecked"}
ORDER = {"pass": 0, "warning": 1, "unchecked": 2, "fail": 3}
from qc_media import rule

TIMED = {
    "video.freeze_frames_within_tolerance": "VIDEO.FREEZE",
    "video.black_frames_within_tolerance": "VIDEO.BLACK",
    "audio.internal_silence_within_tolerance": "AUDIO.SILENCE",
    "audio.leading_silence_within_tolerance": "AUDIO.SILENCE",
    "audio.trailing_silence_within_tolerance": "AUDIO.SILENCE",
}
TIMECODE = r"\d+:\d\d:\d\d[,.]\d{3}"


def request_for(video, subtitle, spec):
    return {
        "operation": "validate",
        "kind": "delivery",
        "input": str(video),
        "subtitle": str(subtitle),
        "parameters": {"silence_threshold_db": rule("AUDIO.SILENCE")["db"]},
        "timeout": 900,
        "rules": {"delivery": {
            "require_video": True, "require_audio": True, "require_subtitle": True,
            "video": {
                "expected_width": spec["size"][0],
                "expected_height": spec["size"][1],
                "expected_frame_rate": float(Fraction(spec["fps"])),
                "frame_rate_tolerance": .005,
                "max_single_freeze_sec": rule(TIMED["video.freeze_frames_within_tolerance"])["block_above_seconds"],
                "max_single_black_sec": rule(TIMED["video.black_frames_within_tolerance"])["block_above_seconds"],
            },
            "audio": {
                "integrated_loudness_target_lufs": spec.get("loudness",rule("AUDIO.LOUDNESS")["target_lufs"]),
                "integrated_loudness_tolerance_lu": rule("AUDIO.LOUDNESS")["tolerance_lu"],
                "max_true_peak_dbfs": rule("AUDIO.LOUDNESS")["peak_dbfs"],
                "max_internal_silence_sec": rule("AUDIO.SILENCE")["block_above_seconds"],
                "max_leading_silence_sec": rule("AUDIO.SILENCE")["block_above_seconds"],
                "max_trailing_silence_sec": rule("AUDIO.SILENCE")["block_above_seconds"],
            },
            "subtitle": {"allow_overlapping_cues": False},
        }},
    }


def execute(request, video, subtitle):
    bootstrap = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('qc_skill.cli',run_name='__main__')"
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-c", bootstrap, str(VENDOR),
           "run", "-", "--json", "--no-cache", "--workspace", str(video.parent)]
    for directory in dict.fromkeys((video.parent, subtitle.parent)):
        cmd += ["--allowed-input-root", str(directory)]
    result = subprocess.run(cmd, input=json.dumps(request), encoding="utf-8",
                            errors="replace", capture_output=True, timeout=930)
    if result.returncode:
        raise RuntimeError((result.stdout or result.stderr or f"exit {result.returncode}")[-1800:])
    response = json.loads(result.stdout)
    if response.get("status") != "completed":
        raise RuntimeError(f"qc-skill 未完成：{response.get('status')}")
    return response


def check_delivery(video, subtitle, spec):
    """Both CLIs use the same FFmpeg measurement and adjudication for shared rules."""
    video,subtitle=Path(video).resolve(),Path(subtitle).resolve()
    if not all(p.is_file() for p in (video,subtitle)):
        return [qa.item("交付文件","fail",video,"缺少成片或字幕")]
    if not all(spec.get(k) for k in ("size","fps","duration")):
        return [qa.item("交付规格","unchecked",video,"清单缺少画幅、帧率或预计时长")]
    duration=float(qa.probe(video)["format"]["duration"])
    if spec.get("qc_engine")=="qc-skill":
        req=request_for(video,subtitle,spec)
        with ThreadPoolExecutor(max_workers=2) as pool:
            native_fut=pool.submit(qa.check_video,video,spec)
            vendor_fut=pool.submit(execute,req,video,subtitle)
            rows=native_fut.result()+qa.check_srt(subtitle,duration)
            try:
                report=vendor_fut.result()["report"]
                # Keep vendor observations as diagnostic evidence. Shared verdicts always come
                # from the canonical frame, audio and subtitle measurements above.
                rows.append(qa.item("qc-skill 测量记录","pass",video,{"checks":report["checks"],"findings":report["findings"]}))
                for r in report["checks"]:
                    if r["status"] in ("UNKNOWN","FAIL","WARN") and r["check_id"] not in TIMED:
                        rows.append(qa.item("qc-skill 专项复查","warning",video,r,"核对辅助引擎测量与统一规则"))
            except (OSError,ValueError,KeyError,RuntimeError,subprocess.TimeoutExpired) as exc:
                rows.append(qa.item("qc-skill 执行","unchecked",video,str(exc)))
        return rows
    return qa.check_video(video,spec)+qa.check_srt(subtitle,duration)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("delivery", type=Path)
    parser.add_argument("--pipeline",type=Path);parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    spec = json.loads(args.delivery.read_text(encoding="utf-8-sig"))
    root=Path(__file__).resolve().parents[1]
    from qc_command import archive,audit
    from qc_gate import pipeline_for,normalize
    if not spec.get("delivery_target") and not args.pipeline:
        result=archive(args.delivery,root,args.output)
        print(json.dumps(result,ensure_ascii=False));return 0
    from delivery_target import target as delivery_target
    if args.pipeline or delivery_target(spec,root)["kind"]=="final":
        pipeline=args.pipeline or args.delivery.resolve().with_name("流水线.json")
        if not pipeline.is_file():
            import os
            pipeline=Path(os.environ.get("FILM_QC_PIPELINE",""))
        if not pipeline.is_file() or normalize(root,json.loads(pipeline.read_text(encoding="utf-8-sig"))["delivery"])!=args.delivery.resolve():
            raise ValueError("正式终检缺少绑定本清单的流水线")
        result=audit(pipeline,root,"formal",args.output)
        print(json.dumps({k:result[k] for k in ("technical_status","admission","review_status")},ensure_ascii=False))
        return 2 if result["admission"]=="BLOCKED" else 0
    base = args.delivery.resolve().parent
    def target(role):
        path = Path(spec[role])
        bound = spec.get('bindings', {}).get(role)
        if bound:
            entry = bound[0] if isinstance(bound,list) else bound
            adopted = (Path(__file__).resolve().parents[1]/entry['path']).resolve()
            if adopted not in ((base/path).resolve(), (Path(__file__).resolve().parents[1]/path).resolve()):
                raise ValueError(f'{role} 交付路径冲突')
            return adopted
        return base/path
    from delivery_target import check_export
    video=target("video")
    try:
        check_export(spec,Path(__file__).resolve().parents[1],video)
    except (ValueError,OSError,RuntimeError,KeyError) as exc:
        print(json.dumps({"status":"fail","check":"独立交付目标","reason":str(exc)},ensure_ascii=False))
        return 2
    rows = check_delivery(video, target("srt"), spec)
    status = max((row["status"] for row in rows), key=ORDER.__getitem__, default="unchecked")
    print(json.dumps({"status": status, "checks": rows}, ensure_ascii=False, indent=2))
    return {"pass": 0, "warning": 0, "fail": 2, "unchecked": 3}[status]


if __name__ == "__main__":
    sys.exit(main())
