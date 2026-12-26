"""Rebuild local mosaic references from an independently decoded locked original."""
from fractions import Fraction
import math
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image

from qc_gate import digest, read


def rectangles(rows, limit, width, height, multiple=False):
    if not isinstance(rows, dict) or not rows:
        raise ValueError("缺少逐帧马赛克坐标")
    result = {}
    for key, value in rows.items():
        n = int(key)
        boxes = value if multiple else [value]
        if str(n) != key or not 0 <= n < limit or not isinstance(boxes, list) or not boxes:
            raise ValueError("马赛克帧号无效")
        for box in boxes:
            if (not isinstance(box, list) or len(box) != 4 or any(type(x) is not int for x in box)
                    or not 0 <= box[0] < box[2] <= width or not 0 <= box[1] < box[3] <= height
                    or box == [0, 0, width, height]):
                raise ValueError("马赛克遮挡框超出局部范围")
        result[n] = boxes
    return result


def read_recipe(spec, root, groups, count):
    from content_safety import review_required
    binding = spec.get("mosaic_reference")
    if binding is None:
        return {}, {}
    path = Path(root) / binding["path"]
    if digest(path) != binding["sha256"]:
        raise ValueError("局部马赛克坐标身份不匹配")
    recipe = read(path)
    if (recipe["schema_version"] != 1 or recipe["edl_sha256"] != digest(Path(root)/spec["edl"])
            or spec.get("render_strategy", "segmented") != "segmented" or spec["size"] != [1920, 1080]):
        raise ValueError("局部马赛克参考与当前 EDL 或渲染方式不符")
    prepack = {}
    for entry in recipe["prepack"]:
        key, n, t = entry["cache_sha256"], entry["frames"], entry["source_in"]
        if key in prepack or type(n) is not int or not 1 <= n <= 14400 or not math.isfinite(t) or t < 0:
            raise ValueError("局部马赛克镜头身份或范围无效")
        prepack[key] = dict(entry, rectangles=rectangles(entry["rectangles"], n, 200, 108, multiple=True))
    postpack = rectangles(recipe["postpack"], count, 640, 360) if recipe["postpack"] else {}
    used = {shot.get("source_reference", {}).get("cache_sha256") for _, _, shot in groups}
    if prepack.keys() - used or not (prepack or postpack):
        raise ValueError("马赛克坐标存在无对应镜头的源")
    for start, stop, shot in groups:
        if (shot.get("source_reference", {}).get("cache_sha256") in prepack
                or any(start <= n < stop for n in postpack)) and not review_required(shot):
            raise ValueError("马赛克源或补码帧必须标记敏感内容待人工审看")
    return prepack, postpack


def pixelate(box, block, minimum):
    frame = Image.fromarray(box)
    size = tuple(max(minimum, n//block) for n in frame.size)
    return np.asarray(frame.resize(size, Image.Resampling.BOX).resize(frame.size, Image.Resampling.NEAREST))


def encode(spec, dest, inputs, frames, output_rate=False):
    from film import encoding_config, video_encoding_args
    rate = Fraction(spec["fps"])
    encoding = encoding_config(spec)
    if encoding["encoder"] != "h264_nvenc":
        raise ValueError("遮挡参考的中间编码须为 NVENC")
    return ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", *map(str, inputs), "-an",
            "-frames:v", str(frames), *video_encoding_args(encoding), "-pix_fmt", "yuv420p",
            *(["-r", str(rate)] if output_rate else []),
            "-enc_time_base", f"{rate.denominator}:{rate.numerator}",
            "-video_track_timescale", str(rate.numerator), str(dest)]


def replay_source(spec, src, entry, folder):
    from film import clip_filter
    from frame_coverage import decoder
    w, h = spec["size"]
    n = entry["frames"]
    path = folder / (entry["cache_sha256"] + ".mp4")
    with decoder(["-ss", f"{entry['source_in']:.6f}", "-i", src, "-vf", clip_filter({}, w, h, spec["fps"]),
                  "-an", "-frames:v", n, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]) as images, subprocess.Popen(
            encode(spec, path, ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", spec["fps"], "-i", "-"], n),
            stdin=subprocess.PIPE) as writer:
        for i in range(n):
            raw = images.read(w*h*3)
            if len(raw) != w*h*3:
                raise ValueError("马赛克原片参考短读")
            if i in entry["rectangles"]:
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3).copy()
                for x1, y1, x2, y2 in entry["rectangles"][i]:
                    crop = frame[round(y1*h/108):round(y2*h/108), round(x1*w/200):round(x2*w/200)]
                    crop[:] = pixelate(crop, 28, 4)
                raw = frame.tobytes()
            writer.stdin.write(raw)
        writer.stdin.close()
        if writer.wait() or images.read(1):
            raise ValueError("重建马赛克参考编码或帧数有误")
    if digest(path) != entry["cache_sha256"]:
        raise ValueError("从原片重建的马赛克画面与采用缓存不一致")
    return path


def replay_postpack(spec, inputs, masks, start, stop, folder):
    from frame_coverage import decoder
    w, h = spec["size"]
    clip = folder / f"postpack-{start}.mp4"
    subprocess.run(encode(spec, clip, inputs, stop-start, output_rate=True), check=True)
    rawfile = clip.with_suffix(".yuv")
    with decoder(["-i", clip, "-an", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"]) as images, rawfile.open("xb") as output:
        for n in range(start, stop):
            raw = images.read(w*h*3//2)
            if len(raw) != w*h*3//2:
                raise ValueError("补码包装参考短读")
            if n in masks:
                raw = bytearray(raw)
                for box in masks[n]:
                    left, top, right, bottom = (x*3 for x in box)
                    left, top = left//2*2, top//2*2
                    right, bottom = (right+1)//2*2, (bottom+1)//2*2
                    for offset, divisor in ((0, 1), (w*h, 2), (w*h*5//4, 2)):
                        plane = np.frombuffer(raw, dtype=np.uint8, count=w*h//divisor**2, offset=offset)
                        crop = plane.reshape(h//divisor, w//divisor)[top//divisor:bottom//divisor,left//divisor:right//divisor]
                        crop[:] = pixelate(crop, 42//divisor, 1)
            output.write(raw)
        if images.read(1):
            raise ValueError("补码包装参考多出帧")
    return ["-f", "rawvideo", "-pixel_format", "yuv420p", "-video_size", f"{w}x{h}",
            "-framerate", spec["fps"], "-i", rawfile]
