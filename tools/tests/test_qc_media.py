import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import qc_media as media
import qc_gate as gate
from qc_subtitles import verify
from qc_report import build
from 成片质检 import request_for

class MediaTests(unittest.TestCase):
    def test_creative_frame_boundary_tolerance(self):
        spec={'fps':'24/1','external_visual_intervals':[{'start':1,'end':3,'marks':['hold_shot']}]}
        for rid in ('VIDEO.BLACK','VIDEO.FREEZE'):
            self.assertEqual(media.interval_row(rid,1-1/48,3+1/48,'file',spec,'abc')['status'],'warning')
            self.assertEqual(media.interval_row(rid,1-.2,3+.2,'file',spec,'abc')['status'],'fail')
    def test_edl_empty_verified_subtitles_and_tight_dialogue(self):
        from film_checks import check_edl
        shots=[{'source':'source.mkv','in':2,'out':4,'at':0,'source_duration':10}]
        self.assertTrue(any(x['status']=='unchecked' for x in check_edl(shots)))
        verified=check_edl(shots,source_subtitles=('source.mkv',[]))
        self.assertTrue(any(x['check']=='对白余量' and x['status']=='pass' for x in verified))
        tight=check_edl(shots,external_visual_review=True,source_subtitles=('source.mkv',[{'start':2.01,'end':3,'text':'一句'}]))
        self.assertTrue(any(x['check']=='对白余量' and x['status']=='warning' for x in tight))
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.sub=self.root/"手改.srt"
        self.spec=dict(episode="EP99",episode_directory=str(self.root),revision="v1",output_video="v1.mp4",
                       fps="24",size=[960,540],burn_subtitles=True,delivery_kind="final")
    def test_black_freeze_silence_boundaries(self):
        for rid in ("VIDEO.BLACK","VIDEO.FREEZE","AUDIO.SILENCE"):
            limit=media.rule(rid)
            def status(n):
                r=media.interval_row(rid,0,n,"file",self.spec,"abc");return r and r["status"]
            with self.subTest(rule=rid):
                self.assertIsNone(status(limit["detect_seconds"]-.01))
                self.assertEqual(status(limit["block_above_seconds"]),"warning")
                self.assertEqual(status(limit["block_above_seconds"]+.01),"fail")
    def test_external_visual_marker_does_not_waive_audio_or_extend_range(self):
        self.spec['external_visual_intervals']=[dict(start=0,end=2.0,marks=['hold_shot'])]
        for rule in ('VIDEO.BLACK','VIDEO.FREEZE'):
            self.assertEqual(media.interval_row(rule,0,2,'file',self.spec,'abc')['status'],'warning')
            self.assertEqual(media.interval_row(rule,0,2.1,'file',self.spec,'abc')['status'],'fail')
        self.assertEqual(media.interval_row('AUDIO.SILENCE',0,10,'file',self.spec,'abc')['status'],'fail')
    def test_waiver_exact_interval_artifact_and_revision(self):
        w=dict(rule_id="VIDEO.BLACK",start=1,end=2,revision="v1",reviewer="剪辑",reason="片尾黑场",evidence="剪辑单 S01",artifact_sha256="abc")
        self.spec["waivers"]=[w]
        def row(a,b,sha="abc"):return media.interval_row("VIDEO.BLACK",a,b,"file",self.spec,sha)
        self.assertEqual(row(1,2)["evidence"]["disposition"],"WAIVED")
        for a,b,sha in [(1,2.01,"abc"),(1,2,"other")]:
            self.assertEqual(row(a,b,sha)["status"],"fail")
        w["revision"]="v0";self.assertEqual(row(1,2)["status"],"fail")
    def test_timed_parser_eof_and_adapter_thresholds(self):
        self.sub.write_bytes(b"synthetic")
        trace="black_start:0 black_end:0.8\nlavfi.freezedetect.freeze_start: 1\nsilence_start: 0.1"
        rows=media.timed_rows(trace,self.sub,4,self.spec)
        self.assertEqual([r["status"] for r in rows],["fail"]*3)
        req=request_for(self.sub,self.sub,dict(self.spec,duration=4))["rules"]["delivery"]
        self.assertEqual(req["video"]["max_single_freeze_sec"],media.rule("VIDEO.FREEZE")["block_above_seconds"])
        self.assertEqual(req["audio"]["max_true_peak_dbfs"],media.rule("AUDIO.LOUDNESS")["peak_dbfs"])
    def test_replay_reason_and_wrong_range(self):
        self.sub.write_bytes(b"video")
        shots=[{"source":"s","in":0,"out":1,"at":a} for a in (0,1)]
        self.assertEqual(media.replay_rows(shots,self.sub,self.spec)[0]["status"],"fail")
        self.spec["waivers"]=[dict(rule_id="EDL.REPLAY",start=1,end=2,artifact_sha256=gate.digest(self.sub),
                                   revision="v1",reviewer="剪辑",reason="剧情回放",evidence="节点表 N02")]
        self.assertEqual(media.replay_rows(shots,self.sub,self.spec)[0]["evidence"]["disposition"],"WAIVED")

    def test_stream_durations_and_fractional_fps(self):
        self.assertTrue(media.duration_ok({"duration":2},{"duration":"2.119"},2,2))
        self.assertFalse(media.duration_ok({"duration":2},{"duration":"2.12"},2,2))
        self.assertFalse(media.duration_ok({},{"duration":2},2,2))
        self.assertTrue(media.fps_ok("24/1","24"));self.assertFalse(media.fps_ok("24/1","24000/1001"))
    def subtitles(self,text,at="00:00:00,000",fps="24"):
        self.sub.write_text(f"1\n{at} --> 00:00:01,000\n{text}\n",encoding="utf-8")
        return verify(self.spec,self.root,self.sub,2,fps)
    def test_actual_libass_and_manual_substitution(self):
        rows=self.subtitles("凯走出书房")
        self.assertEqual(rows[-1]["status"],"pass",rows[-1])
        sha=rows[-1]["evidence"]["srt_sha256"]
        self.assertNotEqual(self.subtitles("凯站在门外")[-1]["evidence"]["srt_sha256"],sha)
        for rows in [self.subtitles("凯"*100),self.subtitles("凯","00:00:00,020"),self.subtitles("凯",fps="25"),self.subtitles("{样式}凯")]:
            self.assertEqual(rows[-1]["status"],"fail")
        self.spec["subtitle_policy"]={"font_file":"不存在.ttf"}
        self.assertEqual(self.subtitles("凯")[-1]["status"],"fail")
    def test_new_specialist_in_passing_stage_cannot_drop_review(self):
        evidence={"result":"pass","nested":{"review_required":[{"track":"A","start":1,"end":2}]}}
        r=build(self.spec,self.root,self.root,{"new":[dict(status="pass",check="new",evidence=evidence)]})
        self.assertEqual(len(r["review_source_index"]["new"]),1)
        missing=build(dict(self.spec,qc_specialist_reports={"新增专项":"缺少.json"}),self.root,self.root,{})
        self.assertEqual(missing["admission"],"BLOCKED")

    def test_every_specialist_pending_is_indexed(self):
        same={"timeline":[1,2],"reason":"波形重复"}
        (self.root/"原声音画同步检查.json").write_text(json.dumps({"review_required":[same,same]}),encoding="utf-8")
        result=build(self.spec,self.root,self.root,{"check_video":[dict(check="规格",status="pass",evidence="ok")]})
        self.assertEqual(result["review_status"],"PENDING")
        self.assertEqual(len([r for r in result["review_required"] if r["evidence"]==same]),1)
        self.assertEqual(len(result["review_source_index"]["原声音画同步检查.json"]),2)
        self.assertEqual(result["admission"],"PASS")
        self.assertIn(result["run_id"],(self.root/"qc_report.md").read_text(encoding="utf-8"))
