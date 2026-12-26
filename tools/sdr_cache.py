"""Verify a completed HDR-to-SDR cache against its original and audit receipt."""
from fractions import Fraction
from pathlib import Path
import re

import film_checks as qa
from production_tools import load, file_digest


def verify(source, cache, receipt_path, root):
    root=Path(root).resolve(); source=Path(source).resolve(); cache=Path(cache).resolve()
    receipt_path=Path(receipt_path).resolve()
    if not cache.is_relative_to(root/'work') or not receipt_path.is_relative_to(root/'work'):
        raise ValueError('SDR缓存与凭据必须位于本机工作目录')
    receipt=load(receipt_path)
    logical_original=Path(receipt.get('original_input') or receipt.get('direct_input','')).resolve()
    if (receipt.get('status')!='verified' or receipt.get('decode_pass') is not True
            or logical_original!=source
            or Path(receipt.get('cache','')).resolve()!=cache
            or receipt.get('input_sha256')!=file_digest(source)
            or receipt.get('cache_sha256')!=file_digest(cache)):
        raise ValueError('SDR缓存身份、原片或完整解码凭据不符')
    if receipt.get('original_input'):
        direct=Path(receipt.get('direct_input','')).resolve()
        conversion=receipt.get('conversion',{})
        if (not direct.is_relative_to(root/'work') or not direct.is_file()
                or receipt.get('direct_input_sha256')!=file_digest(direct)
                or Path(conversion.get('input','')).resolve()!=source
                or Path(conversion.get('output','')).resolve()!=direct
                or conversion.get('input_sha256')!=receipt['input_sha256']
                or conversion.get('output_sha256')!=receipt['direct_input_sha256']
                or conversion.get('progress_end') is not True
                or conversion.get('dup_frames')!=0 or conversion.get('drop_frames')!=0
                or not re.fullmatch(r'[0-9a-f]{64}',str(receipt.get('video_input_sha256','')))
                or receipt.get('video_input_sha256')!=receipt.get('video_cache_sha256')):
            raise ValueError('SDR无损修复中间文件或视频流一致性凭据不符')
    audio=receipt.get('audio',{})
    if (not re.fullmatch(r'[0-9a-f]{64}',str(audio.get('input_sha256',''))) or audio['input_sha256']!=audio.get('cache_sha256')
            or audio.get('source_stream_index') is None or audio.get('cache_stream_index') is None):
        raise ValueError('SDR缓存缺少原片音轨一致性凭据')
    a,b=qa.probe(source),qa.probe(cache)
    try:
        av=next(s for s in a['streams'] if s['codec_type']=='video')
        bv=next(s for s in b['streams'] if s['codec_type']=='video')
        aa=next(s for s in a['streams'] if s['index']==audio['source_stream_index'] and s['codec_type']=='audio')
        ba=next(s for s in b['streams'] if s['index']==audio['cache_stream_index'] and s['codec_type']=='audio')
    except StopIteration:
        raise ValueError('SDR缓存或原片缺少指定的视频或音频流')
    if (bv.get('color_transfer')!='bt709' or bv.get('color_primaries')!='bt709'
            or bv.get('color_space')!='bt709' or (av['width'],av['height'])!=(bv['width'],bv['height'])
            or any(x.get('side_data_type') in ('Mastering display metadata','Content light level metadata','DOVI configuration record') for x in bv.get('side_data_list',[]))
            or Fraction(av['r_frame_rate'])!=Fraction(bv['r_frame_rate'])
            or (bv.get('avg_frame_rate') not in (None,'0/0') and Fraction(bv['avg_frame_rate'])!=Fraction(bv['r_frame_rate']))
            or abs(float(a['format']['duration'])-float(b['format']['duration']))>.1
            or abs(float(av.get('start_time',0))-float(bv.get('start_time',0)))>.05
            or aa.get('codec_name')!=ba.get('codec_name')
            or abs(float(aa.get('start_time',0))-float(ba.get('start_time',0)))>.05):
        raise ValueError('SDR缓存色彩、尺寸、帧率、时长或音视频起点不符')
    return receipt
