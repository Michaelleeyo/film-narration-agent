import unittest
import numpy as np
import tempfile,json,subprocess
from pathlib import Path
from original_sync_checks import audit
from original_sync_checks import waveform_offset,RATE
class SyncTests(unittest.TestCase):
    def test_aligned_noise(self):
        x=np.random.default_rng(4).normal(0,.1,(RATE,2));p=int(.3*RATE);y=np.pad(x,((p,p),(0,0)))
        r=waveform_offset(x,y,.3,1/24);self.assertEqual(r['status'],'pass');self.assertAlmostEqual(r['offset_seconds'],0,places=3)
    def test_delayed_audio_measured(self):
        x=np.random.default_rng(4).normal(0,.1,(RATE,2));p=int(.3*RATE);delay=int(.12*RATE);y=np.pad(x,((p+delay,p-delay),(0,0)))
        r=waveform_offset(x,y,.3,1/24);self.assertEqual(r['status'],'pass');self.assertAlmostEqual(r['offset_seconds'],.12,places=3);self.assertGreater(abs(r['offset_seconds']),1/24+.002)
    def test_structural_offset_blocks_before_export(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/'source.mp4').write_bytes(b'fixture')
            def save(name,data):(root/name).write_text(json.dumps(data),encoding='utf-8')
            save('events.json',[dict(kind='original',id='o1',at=30,duration=3,source_in=1,source_out=4)])
            save('edl.json',[dict(source='source.mp4',at=30,**{'in':1,'out':4})])
            save('mix.json',dict(tracks=[dict(role='original',original_id='o1',file='source.mp4',stream_index=1,at=30.12,duration=3,**{'in':1})]))
            spec=dict(sync_policy=dict(enabled=True),original_sound_policy=dict(events='events.json'),edl='edl.json',sound_policy=dict(plan='mix.json'),source='source.mp4',source_audio_index=1)
            result=audit(spec,root)
            self.assertEqual(result['result'],'needs_work');self.assertIn('original_audio_timeline_mismatch',[x['code'] for x in result['issues']])
    def test_real_export_aac_sync_and_120ms_error(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=160x120:rate=24:duration=7','-f','lavfi','-i','anoisesrc=sample_rate=48000:duration=7:seed=42:amplitude=0.2','-c:v','libx264','-preset','ultrafast','-c:a','pcm_s16le','-shortest',str(root/'source.mkv')],check=True)
            def save(name,data):(root/name).write_text(json.dumps(data),encoding='utf-8')
            save('events.json',[dict(kind='original',id='o1',at=1,duration=4,source_in=1,source_out=5)])
            save('edl.json',[dict(source='source.mkv',at=0,**{'in':0,'out':7})])
            save('mix.json',dict(tracks=[dict(role='original',original_id='o1',file='source.mkv',stream_index=1,at=1,duration=4,**{'in':1})]))
            spec=dict(sync_policy=dict(enabled=True),original_sound_policy=dict(events='events.json'),edl='edl.json',sound_policy=dict(plan='mix.json'),source='source.mkv',source_audio_index=1,output_video='export.mp4',size=[160,120],fps=24)
            for delay in (0,120):
                subprocess.run(['ffmpeg','-nostdin','-y','-v','error','-i',str(root/'source.mkv'),'-map','0:v','-map','0:a','-c:v','copy','-af',f'adelay={delay}:all=1','-c:a','aac',str(root/'export.mp4')],check=True)
                result=audit(spec,root,final=True)
                if delay:self.assertIn('original_export_offset',[x['code'] for x in result['issues']])
                else:self.assertEqual(result['result'],'pass',result)
    def test_silence_never_claims_sync(self):
        r=waveform_offset(np.zeros((RATE,2)),np.zeros((int(RATE*1.6),2)),.3,1/24);self.assertEqual(r['status'],'pending_review')
    def test_cached_edges_and_decimal_adjacent_cut(self):
        from editorial_tools import digest
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=160x120:rate=24:duration=10','-f','lavfi','-i','anoisesrc=sample_rate=48000:duration=10:seed=42:amplitude=0.2','-c:v','libx264','-preset','ultrafast','-c:a','pcm_s16le','-shortest',str(root/'source.mkv')],check=True)
            subprocess.run(['ffmpeg','-nostdin','-v','error','-ss','1.0005','-i',str(root/'source.mkv'),'-t','7','-vn','-ac','2',str(root/'cache.wav')],check=True)
            def save(name,data):(root/name).write_text(json.dumps(data),encoding='utf-8')
            save('events.json',[dict(kind='original',id='o1',at=1,duration=7,source_in=1,source_out=8)])
            save('edl.json',[dict(source='source.mkv',at=0,**{'in':0,'out':1.00000000000001}),dict(source='source.mkv',at=1,**{'in':1,'out':8})])
            save('mix.json',dict(tracks=[dict(role='original',original_id='o1',file='cache.wav',sha256=digest(root/'cache.wav'),source_reference=dict(file='source.mkv',source_in=1,stream_index=1),at=1,duration=7,**{'in':0})]))
            spec=dict(sync_policy=dict(enabled=True),original_sound_policy=dict(events='events.json'),edl='edl.json',sound_policy=dict(plan='mix.json'),source='source.mkv',source_audio_index=1)
            result=audit(spec,root)
            self.assertEqual(result['result'],'pass',result)
    def test_periodic_wave_not_unambiguous(self):
        x=np.sin(np.arange(RATE)*2*np.pi*100/RATE);x=np.column_stack([x,x]);p=int(.3*RATE);y=np.tile(x,(3,1))[:RATE+2*p]
        self.assertEqual(waveform_offset(x,y,.3,1/24)['status'],'pending_review')
if __name__=='__main__':unittest.main()
