import tempfile
from pathlib import Path
import unittest
from qc_gate import digest
from critical_tokens import compare,check,deferred_policy,is_deferred_name
import json

class TokenTests(unittest.TestCase):
    def diff(self,a,b,names=()):
        return compare(a,[dict(start=0,end=2,text=b)],names,2)
    def test_missing_negation_at_high_similarity(self):
        p=self.diff("迈克尔明明听见女儿说了不，可最后他还是走了","迈克尔明明听见女儿说了，可最后他还是走了")
        self.assertEqual(p[0]["expected"],"不")
    def test_added_negation_and_repeated_name(self):
        self.assertTrue(self.diff("他愿意","他不愿意"))
        self.assertTrue(self.diff("玛丽回望，玛丽说不","玛丽回望，玛利说不",["玛丽"]))
    def test_amount_and_units(self):
        for a,b in [("六亿","6亿"),("十二人","12人"),("两百美元","200美元"),("三点五亿","3.5亿"),("负三","-3"),("百分之六","6%")]:
            with self.subTest(a=a):self.assertFalse(self.diff(a,b))
        for b in ("六万","六亿美元","七亿"):
            with self.subTest(b=b):self.assertTrue(self.diff("六亿",b))
    def test_negative_amount_and_real_last_segment_padding(self):
        self.assertTrue(self.diff("负三","三"))
        self.assertFalse(compare("到了",[dict(text="到了",start=4.24,end=6.46)],[],6.339))
        with self.assertRaises(ValueError):compare("到了",[dict(text="到了",start=4.24,end=8.46)],[],6.339)
    def test_short_unprotected_not_mislabeled(self):
        self.assertFalse(self.diff("他说故事","她说故事"))
    def test_empty_or_wrong_timing(self):
        for segments in ([],[dict(start=2,end=3,text="不")]):
            with self.assertRaises(ValueError):compare("不",segments,[],2)
    def test_adjudication_must_bind_wav_occurrence_and_listening(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"段.wav";p.write_bytes(b"voice")
            row=dict(id="U",file=str(p),sha256=digest(p),text="玛丽",duration_seconds=2)
            s=[dict(start=0,end=2,text="玛利")]
            result=check(row,s,["玛丽"],tmp)
            self.assertEqual(result["status"],"fail")
            judgment=dict(result["evidence"]["open"][0],disposition="FALSE_POSITIVE",method="listen",reviewer="审听人",reason="同音转写",wav_sha256=digest(p))
            row["listening"]=dict(asr_adjudications=[judgment])
            self.assertEqual(check(row,s,["玛丽"],tmp)["status"],"pass")
            judgment["wav_sha256"]="stale"
            self.assertEqual(check(row,s,["玛丽"],tmp)["status"],"fail")

    def test_deferred_name_is_narrow_and_never_claims_listening(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'voice.wav'; p.write_bytes(b'voice')
            row=dict(id='U',file=str(p),sha256=digest(p),text='尚宇来了',duration_seconds=2)
            segments=[dict(start=0,end=2,text='上雨来了')]
            self.assertEqual(check(row,segments,['尚宇'],tmp)['status'],'fail')
            result=check(row,segments,['尚宇'],tmp,{'尚宇'})
            self.assertEqual(result['status'],'pass')
            self.assertEqual(result['evidence']['listening'],'pending')
            self.assertEqual(result['evidence']['deferred_proper_nouns'][0]['expected'],'尚宇')
            for expected, recognized in [('尚宇','上'),('尚宇','上雨了'),('尚宇','不雨'),('尚宇','17'),('尚宇','死亡'),('其他','上雨')]:
                self.assertFalse(is_deferred_name(dict(expected=expected,recognized=recognized),{'尚宇'}))
            self.assertFalse(is_deferred_name(dict(expected='艺智',recognized='一只'),{'艺智':set()}))
            self.assertTrue(is_deferred_name(dict(expected='艺智',recognized='一只'),{'艺智':{'一只'}}))
            self.assertEqual(check(row,[dict(start=0,end=2,text='上雨不来了')],['尚宇'],tmp,{'尚宇'})['status'],'fail')
            row['sha256']='bad'
            with self.assertRaises(ValueError): check(row,segments,['尚宇'],tmp,{'尚宇'})

    def test_deferred_policy_binds_episode_authorization_and_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'script').write_text('稿',encoding='utf-8')
            vocab=root/'names.json'; auth=root/'auth.json'
            vocab.write_text(json.dumps({'episode':'EP1','terms':['尚宇']},ensure_ascii=False),encoding='utf-8')
            auth.write_text(json.dumps({'episode':'EP1','action':'deferred_proper_noun_spot_check','script_sha256':digest(root/'script'),'user_instruction':'用户授权'}),encoding='utf-8')
            policy={'enabled':True,'vocabulary_path':'names.json','vocabulary_sha256':digest(vocab),'authorization_path':'auth.json','authorization_sha256':digest(auth)}
            spec={'episode':'EP1','script':'script','deferred_proper_noun_spot_check':policy}
            self.assertEqual(deferred_policy(spec,root),{'尚宇':set()})
            spec['episode']='EP2'
            with self.assertRaises(ValueError): deferred_policy(spec,root)
            spec['episode']='EP1'; vocab.write_text('{}',encoding='utf-8')
            with self.assertRaises(ValueError): deferred_policy(spec,root)

    def test_shorthand_chinese_numbers(self):
        from critical_tokens import compare, value, is_deferred_name, is_ordinary_zero_homophone
        self.assertEqual(str(value('一万五')), '15000')
        self.assertEqual(str(value('一万零五')), '10005')
        self.assertEqual(str(value('三千二')), '3200')
        self.assertEqual(str(value('二百五')), '250')
        self.assertEqual(compare('人死了却能赔一万五。', [{'text': '人死了却能赔15000', 'start': 0.0, 'end': 2.0}], [], 2.0), [])
        self.assertTrue(is_deferred_name({'expected': '里玛丽', 'recognized': '历马力'}, {'玛丽': set()}))
        self.assertTrue(is_ordinary_zero_homophone({'expected': '临', 'recognized': '零'}))
        self.assertFalse(is_ordinary_zero_homophone({'expected': '五', 'recognized': '零'}))
