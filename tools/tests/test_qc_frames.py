import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from frame_coverage import geometry,scan

class FrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix="逐帧测试")
        cls.root=Path(cls.temp.name)
        cls.source=cls.root/"采用原片.mkv"
        cls.video=cls.root/"交付.mkv"
        def run(args):
            subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-y",*map(str,args)],check=True)
        cls.ff=staticmethod(run)
        run(["-f","lavfi","-i","testsrc2=size=480x272:rate=24:duration=2","-c:v","ffv1",cls.source])
        run(["-i",cls.source,"-c","copy",cls.video])
        cls.shots=[{"at":0,"in":0,"out":1,"source":str(cls.source)},{"at":1,"in":1,"out":2,"source":str(cls.source),"mosaic":False}]
        (cls.root/"镜头.json").write_text(json.dumps(cls.shots),encoding="utf-8")
        cls.spec=dict(source=str(cls.source),edl="镜头.json",size=[480,272],fps="24/1")
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def test_clean_and_audio_only_reuse(self):
        first=scan(self.spec,self.root,self.video)
        self.assertEqual(first["result"],"PASS",first.get("error") or first["mismatches"][:2])
        self.assertEqual(first["scanned"],[[0,48]])
        new=self.root/"换声.mkv"
        self.ff(["-i",self.video,"-f","lavfi","-i","sine=duration=2","-c:v","copy","-c:a","flac",new])
        reused=scan(self.spec,self.root,new,first)
        self.assertEqual(reused["reused"],[[0,48]])
        self.assertEqual(reused["result"],"PASS")
        first["segments"][0]["identity"]="edited"
        self.assertEqual(scan(self.spec,self.root,self.video,first)["scanned"],[[0,48]])
    def test_corruption_one_frame_on_seam(self):
        clean=scan(self.spec,self.root,self.video)
        broken=self.root/"花屏.mkv"
        self.ff(["-i",self.video,"-vf","drawbox=x=100:y=140:w=120:h=100:color=green:t=fill:enable='eq(n,24)'","-c:v","ffv1",broken])
        result=scan(self.spec,self.root,broken,clean)
        self.assertEqual(result["result"],"FAIL")
        self.assertEqual([r["frame"] for r in result["mismatches"]],[24])
        self.assertEqual(result["seams"],[[21,27]])
        self.assertEqual(result["missing"],[])
    def test_changed_group_rechecks_neighbors_and_reuses_distant_frames(self):
        shots=[]
        for i in range(6):
            shots.append({"at":i/3,"in":i/3,"out":(i+1)/3,"source":str(self.source),"mosaic":bool(i%2)})
        (self.root/"多段.json").write_text(json.dumps(shots),encoding="utf-8")
        spec=dict(self.spec,edl="多段.json")
        prior=scan(spec,self.root,self.video)
        self.assertEqual(prior["result"],"PASS",prior.get("error") or prior["mismatches"][:2])
        broken=self.root/"局部.mkv"
        self.ff(["-i",self.video,"-vf","drawbox=x=10:y=30:w=120:h=64:color=green:t=fill:enable='eq(n,24)'","-c:v","ffv1",broken])
        result=scan(spec,self.root,broken,prior)
        self.assertEqual(result["scanned"],[[16,40]]);self.assertEqual(result["reused"],[[0,16],[40,48]])
        self.assertEqual(result["missing"],[]);self.assertEqual(result["result"],"FAIL")

    def test_missing_tail_and_reference(self):
        short=self.root/"少一帧.mkv";self.ff(["-i",self.video,"-frames:v","47","-c:v","ffv1",short])
        r=scan(self.spec,self.root,short)
        self.assertEqual(r["result"],"FAIL");self.assertTrue(r["missing"]);self.assertEqual(r["absent_delivery_frames"],[[47,48]])
        wrong=copy.deepcopy(self.shots);wrong[-1]["source"]=str(self.root/"不存在.mkv")
        (self.root/"缺源.json").write_text(json.dumps(wrong),encoding="utf-8")
        r=scan(dict(self.spec,edl="缺源.json"),self.root,self.video)
        self.assertEqual(r["result"],"FAIL");self.assertTrue(r["missing"])
    def test_gap_is_blocked(self):
        gap=copy.deepcopy(self.shots);gap[-1]["at"]+=.1
        with self.assertRaises(ValueError):geometry(gap,24)
