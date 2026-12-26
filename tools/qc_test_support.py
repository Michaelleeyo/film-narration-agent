"""Content-bound synthetic upstream records for isolated producer and publisher tests."""
from pathlib import Path
import json
from qc_gate import issue,GATES

def prerequisites(spec,base,root,through):
    from qc_gate import scratch
    if not scratch(base):raise ValueError("合成测试仅限隔离临时目录")
    base=Path(base)
    def write(name,value):
        path=base/name
        path.write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")
        return str(path)
    dummy=write("synthetic-input.json",{"purpose":"fixture"})
    for key in ("nodes","blind_review","script","narration_units","opener_review","voice_config","scene_review","mix","subtitle"):
        spec.setdefault(key,dummy)
    spec.setdefault("voice_manifest",write("synthetic-ready.json",{"segments":[{"id":"U","file":dummy}]}))
    spec.setdefault("sound_policy",dict(plan=write("synthetic-mix.json",{"tracks":[{"file":dummy}]})))
    spec.setdefault("edl",write("synthetic-edl.json",[{"source":dummy}]))
    spec.setdefault("episode","EP99")
    spec.setdefault("episode_directory",str(base))
    for gate in GATES:
        issue(spec,root,gate,[dict(status="pass",evidence=dict(fixture=gate,purpose="已知合成上游，用于验证写入入口"))])
        if gate==through:break
