import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sdr_cache
import delivery_target
from production_tools import file_digest


class SDRCacheTests(unittest.TestCase):
    def test_final_cannot_silently_use_original_hdr_shot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);original=root/'original.mkv';original.write_bytes(b'x')
            spec={'source':str(original),'sdr_cache':'work/sdr.mkv','edl':'shots.json',
                  'delivery_target':{'sha256':'target'}}
            goal={'kind':'final','source':str(original),'size':[1920,1080]}
            with patch.object(delivery_target,'target',return_value=goal), patch.object(
                    delivery_target,'dimensions',return_value=[1480,1080]), patch.object(
                    delivery_target,'load',return_value=[{'source':str(original)}]):
                with self.assertRaisesRegex(ValueError,'必须使用已核验转换缓存'):
                    delivery_target.source_proof(spec,root)

    def test_bound_cache_and_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); work=root/'work';work.mkdir()
            source=root/'source.mkv';cache=work/'sdr.mkv';receipt=work/'receipt.json'
            source.write_bytes(b'original');cache.write_bytes(b'converted')
            data={'status':'verified','decode_pass':True,'direct_input':str(source),'cache':str(cache),
                  'input_sha256':file_digest(source),'cache_sha256':file_digest(cache),
                  'audio':{'input_sha256':'a'*64,'cache_sha256':'a'*64,'source_stream_index':1,'cache_stream_index':1}}
            receipt.write_text(json.dumps(data),encoding='utf8')
            video={'codec_type':'video','index':0,'width':1480,'height':1080,'r_frame_rate':'24000/1001','start_time':'0'}
            audio={'codec_type':'audio','index':1,'codec_name':'eac3','start_time':'0'}
            original={'streams':[video,audio],'format':{'duration':'100'}}
            converted={'streams':[{**video,'color_transfer':'bt709','color_primaries':'bt709','color_space':'bt709'},audio],
                       'format':{'duration':'100.01'}}
            with patch.object(sdr_cache.qa,'probe',side_effect=[original,converted]):
                self.assertEqual(sdr_cache.verify(source,cache,receipt,root)['status'],'verified')
            dirty={'streams':[{**converted['streams'][0],'side_data_list':[{'side_data_type':'Mastering display metadata'}]},audio],
                   'format':{'duration':'100.01'}}
            with patch.object(sdr_cache.qa,'probe',side_effect=[original,dirty]):
                with self.assertRaisesRegex(ValueError,'色彩'):sdr_cache.verify(source,cache,receipt,root)
            intermediate=work/'intermediate.mkv';intermediate.write_bytes(b'intermediate')
            chained={**data,'original_input':str(source),'direct_input':str(intermediate),
                     'direct_input_sha256':file_digest(intermediate),
                     'video_input_sha256':'b'*64,'video_cache_sha256':'b'*64,
                     'conversion':{'input':str(source),'output':str(intermediate),'input_sha256':file_digest(source),
                                   'output_sha256':file_digest(intermediate),'progress_end':True,'dup_frames':0,'drop_frames':0}}
            receipt.write_text(json.dumps(chained),encoding='utf8')
            with patch.object(sdr_cache.qa,'probe',side_effect=[original,converted]):
                self.assertEqual(sdr_cache.verify(source,cache,receipt,root)['direct_input'],str(intermediate))
            receipt.write_text(json.dumps(data),encoding='utf8')
            cache.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'身份'):sdr_cache.verify(source,cache,receipt,root)
            cache.write_bytes(b'converted');data['audio']['cache_sha256']='different';receipt.write_text(json.dumps(data),encoding='utf8')
            with self.assertRaisesRegex(ValueError,'音轨'):sdr_cache.verify(source,cache,receipt,root)

