import tempfile,unittest
from pathlib import Path
from handoff_tools import stamp
from production_tools import file_digest,save
from deferred_subtitle import build,verify_authorization
from subtitle_layout import snap
from fractions import Fraction
from unittest.mock import patch
from types import SimpleNamespace
from deferred_subtitle import align_to_pauses, segment_guided_words, source_dialogue
class DeferredSubtitleTests(unittest.TestCase):
 def test_original_subtitles_intersect_exact_source_window(self):
  cues=[{'start':1,'end':2,'text':'之前'},{'start':2.1,'end':3.2,'text':'台词'}]
  self.assertEqual(source_dialogue(cues,{'source_in':2,'source_out':3})[0]['text'],'台词')
  self.assertEqual(source_dialogue(cues,{'source_in':3.2,'source_out':4}),[])
 def test_segment_guided_words_tracks_whisper_segments(self):
  text='他们面前，正是那张石桌。两个人倒上烧酒。'
  row={'qa':{'segments':[
   {'text':'他们面前','start':0.8,'end':2.2},
   {'text':'正是那张石桌','start':3.0,'end':5.5},
   {'text':'两个人倒上烧酒','start':6.0,'end':7.5},
  ]}}
  words=segment_guided_words(text,8.0,row)
  idx_z=text.index('正')
  self.assertGreaterEqual(words[idx_z]['start'],2.8)
  self.assertLessEqual(words[text.index('桌')]['end'],5.6)
  self.assertGreaterEqual(words[text.index('两')]['start'],5.8)
  text2='浩锡看着大海，沉默了很久。'
  row2={'qa':{'segments':[{'text':'好奇看着大海','start':0.2,'end':2.0}]}}
  words2=segment_guided_words(text2,4.0,row2)
  self.assertEqual(len(words2),len(text2))
  self.assertLess(words2[-2]['start'],words2[-2]['end'])
  self.assertLessEqual(words2[-1]['end'],4.0)
 def test_fallback_uses_measured_pause(self):
  cues=[{'start':0,'end':2,'text':'第一句'},{'start':2,'end':4,'text':'第二句'}]
  result=SimpleNamespace(stderr='silence_start: 1.8\nsilence_end: 2.3')
  with patch('runtime_support.run', return_value=result):
   actual=align_to_pauses(cues,'voice.wav',4)
  self.assertEqual((actual[0]['end'],actual[1]['start']),(1.8,2.3))
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);(self.root/'a.wav').write_bytes(b'a')
  self.units=[{'id':'u','text':'你好。'}];self.row={'id':'u','text':'你好。','eligible':True,'duration_seconds':1,'file':'a.wav','sha256':file_digest(self.root/'a.wav')};self.manifest={'segments':[self.row]};self.events=[{'id':'u','kind':'narration','at':0,'duration':1}];self.spec={'episode':'EP','subtitle_policy':{}};self.auth={'enabled':True,'mode':'deferred_subtitle_timing_review','episode':'EP','units_sha256':stamp(self.units),'events':{'u':stamp(self.events[0])}};self.forced={'items':[{'id':'u','wav_sha256':self.row['sha256'],'words':[{'text':'你','start':0.1,'end':0.4},{'text':'好','start':0.4,'end':0.8}]}]}
 def test_authorized_and_identity(self):
  fixes,pending=build(self.spec,self.root,self.units,self.manifest,self.events,self.auth,self.forced,{})
  self.assertEqual(len(pending),1); self.assertEqual(fixes['u']['cues'][0]['text'],'你好')
  save(self.root/'auth.json',self.auth);self.spec['deferred_subtitle_timing_review']='auth.json';verify_authorization(self.spec,self.root,self.units,self.events,fixes)
  self.events[0]['duration']=2
  with self.assertRaises(ValueError):verify_authorization(self.spec,self.root,self.units,self.events,fixes)
 def test_unauthorized_and_hard_limits(self):
  self.auth['enabled']=False
  with self.assertRaises(ValueError):build(self.spec,self.root,self.units,self.manifest,self.events,self.auth,self.forced,{})
  with self.assertRaises(ValueError):snap([{'text':'字'*23,'start':0,'end':1}],self.events[0],Fraction(24),{'max_line_chars':22})
if __name__=='__main__':unittest.main()
