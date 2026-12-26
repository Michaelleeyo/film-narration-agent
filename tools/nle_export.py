"""Export aligned assets from a formally verified film project."""
import argparse
import csv
import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
from media_digest import sha256
from music_checks import track_span
from production_tools import mix_track_filter
from qc_gate import verify, issue


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def verify_inputs(spec, root):
    from film_checks import probe
    from qc_subtitles import verify as check_subtitles
    from content_safety import check_edl
    from external_final import validate
    verify(spec, root, 'check_audio')
    verify(spec, root, 'master')
    shots = read(root/spec['edl'])
    locked = spec.get('external_locked', {})
    if locked.get('editorial_spec') and validate(spec, root):
        check_edl(shots, read(root/locked['editorial_spec']))
    duration = float(probe(root/spec['mix'])['format']['duration'])
    end = max(float(s['at']) + float(s['out']) - float(s['in']) for s in shots)
    if abs(duration - end) > .05:
        raise ValueError('分轨母带与 EDL 时长不一致')
    sub = root/spec['subtitle']
    # Validate the planned typography and SRT before the optional video burn.
    rows = check_subtitles(dict(spec, burn_subtitles=True), root, sub, duration, spec['fps'])
    issue(spec, root, 'nle_subtitles', rows)
    return verify(spec, root, 'nle_subtitles')


def write_stem(path, root, duration, tracks):
    rate = 48000
    signal = np.zeros((round(duration * rate), 2), dtype=np.float32)
    for track in tracks:
        stream = str(track['stream_index']) if 'stream_index' in track else 'a:0'
        raw = subprocess.check_output(['ffmpeg','-nostdin','-v','error','-i',str(root/track['file']),
                                       '-map','0:'+stream,'-af',mix_track_filter(track),
                                       '-ar',str(rate),'-ac','2','-f','f32le','-'])
        data = np.frombuffer(raw, dtype='<f4').reshape(-1, 2)
        at = round(track_span(track)[0] * rate)
        count = min(len(data), len(signal)-at)
        if count > 0:
            signal[at:at+count] += data[:count]
    subprocess.run(['ffmpeg','-v','error','-n','-f','f32le','-ar',str(rate),'-ac','2','-i','-',
                    '-c:a','pcm_f32le',str(path)], input=signal.astype('<f4', copy=False).tobytes(), check=True)


def export(spec, root, output):
    receipt = verify_inputs(spec, root)
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    shots = read(root/spec['edl'])
    plan = read(root/spec['sound_policy']['plan'])
    sub = root/spec['subtitle']
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix='.nle-') as staging:
        folder = Path(staging)/'package'
        folder.mkdir()
        shutil.copyfile(sub, folder/'字幕.srt')
        shutil.copyfile(root/spec['edl'], folder/'EDL.json')
        for role, name in [('narration','旁白.wav'), ('music','配乐.wav')]:
            write_stem(folder/name, root, plan['duration'], [t for t in plan['tracks'] if t['role'] == role])
        clips = folder/'同期高光'
        clips.mkdir()
        with (folder/'时间线.csv').open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['类型','素材','成片入点秒','时长秒','源素材','源入点秒','源出点秒'])
            writer.writerow(['旁白','旁白.wav',0,plan['duration']])
            writer.writerow(['配乐','配乐.wav',0,plan['duration']])
            writer.writerow(['字幕','字幕.srt',0,plan['duration']])
            for shot in shots:
                writer.writerow(['镜头','',shot['at'],shot['out']-shot['in'],shot['source'],shot['in'],shot['out']])
            for index, track in enumerate(t for t in plan['tracks'] if t['role']=='original'):
                name = f'{index+1:03}.mp4'
                start, duration = float(track['at']), float(track['duration'])
                source_in = float(track.get('in',0))
                candidates = [s for s in shots if float(s['at']) <= start+.001 and float(s['at'])+float(s['out'])-float(s['in']) >= start+duration-.001]
                if len(candidates) != 1:
                    raise ValueError('同期高光须由单个连续已定位源镜头覆盖')
                shot = candidates[0]
                picture_in = float(shot['in']) + start - float(shot['at'])
                stream = '1:'+str(track['stream_index']) if 'stream_index' in track else '1:a:0'
                subprocess.run(['ffmpeg','-nostdin','-v','error','-n','-ss',str(picture_in),'-i',str(root/shot['source']),
                                '-ss',str(source_in),'-i',str(root/track['file']),
                                '-map','0:v:0','-map',stream,'-t',str(duration),'-vf','format=yuv420p',
                                '-c:v','h264_nvenc','-c:a','aac',str(clips/name)],check=True)
                writer.writerow(['同期高光',f'同期高光/{name}',start,duration,track['file'],track.get('in',0)])
        if verify(spec, root, 'nle_subtitles') != receipt:
            raise ValueError('导出期间同版凭据发生变化')
        files = {p.relative_to(folder).as_posix():sha256(p) for p in folder.rglob('*') if p.is_file()}
        (folder/'交接凭据.json').write_text(json.dumps(dict(subtitle_receipt=receipt,files=files), ensure_ascii=False,indent=2),encoding='utf-8')
        folder.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pipeline', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    export(read(args.pipeline), Path.cwd(), args.output)
