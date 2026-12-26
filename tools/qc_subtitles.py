"""A single ASS style for render, independent references and real libass safety checks."""
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from fractions import Fraction
from PIL import ImageFont
from qc_gate import config,digest,stamp
from film_checks import item,run,srt_time

def style(spec,root):
    cfg=config()["rules"]["SUB.BURN_LAYOUT"]
    policy=spec.get("subtitle_policy",{})
    width,height=spec["size"]
    font=(Path(root)/policy.get("font_file",cfg["font_file"])).resolve()
    pixels=int(policy.get("font_pixels",round(height*cfg["size_fraction"])))
    margin=int(policy.get("safe_margin_pixels",round(width*cfg["side_fraction"])))
    bottom=int(policy.get("safe_bottom_pixels",round(height*cfg["bottom_fraction"])))
    if min(pixels,width-2*margin,height-2*bottom)<=0 or min(margin,bottom)<0:raise ValueError("字幕字号或安全区无效")
    face=ImageFont.truetype(str(font),pixels)
    return dict(font_file=str(font),font_sha256=digest(font),family=face.getname()[0],size=pixels,
                width=width,height=height,margin=margin,bottom=bottom,outline=cfg["outline_pixels"],wrap=2)

def cues(text):
    for block in re.split(r"\n\s*\n",text.replace("\r","").strip()):
        lines=block.splitlines()
        if len(lines)<3:raise ValueError("字幕块缺行")
        a,b=lines[1].split(" --> ")
        yield srt_time(a),srt_time(b),"\n".join(lines[2:])

def ass_time(seconds):
    t=math.floor(seconds*100+1e-6)
    return f"{t//360000}:{t//6000%60:02}:{t//100%60:02}.{t%100:02}"

def ass_text(rows,s):
    lines=["[Script Info]","ScriptType: v4.00+","ScaledBorderAndShadow: yes","WrapStyle: 2",
           f"PlayResX: {s['width']}",f"PlayResY: {s['height']}","[V4+ Styles]",
           "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
           f"Style: Default,{s['family']},{s['size']},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{s['outline']},0,2,{s['margin']},{s['margin']},{s['bottom']},1",
           "[Events]","Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for a,b,text in rows:
        if any(c in text for c in ("{","}","\\","<",">")):raise ValueError("字幕包含未核准的样式覆盖")
        lines.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Default,,0,0,0,,"+text.replace("\n",r"\N"))
    return "\n".join(lines)+"\n"

def filter_for(rows,s,folder):
    from qc_gate import atomic
    content=ass_text(rows,s);folder=Path(folder).resolve()
    local=folder/("fonts-"+s["font_sha256"][:20])
    local.mkdir(parents=True,exist_ok=True)
    font=local/("face"+Path(s["font_file"]).suffix)
    if not font.is_file():
        try:os.link(s["font_file"],font)
        except FileExistsError:pass
        except OSError:shutil.copyfile(s["font_file"],font)
    if digest(font)!=s["font_sha256"]:raise ValueError("烧录字体与采用文件不一致")
    path=folder/(hashlib.sha256(content.encode()).hexdigest()[:24]+".ass")
    if not path.is_file():atomic(path,content)
    def escape(p):return str(p).replace("\\","/").replace(":","\\:").replace("'","'\\''")
    return f"ass=filename='{escape(path)}':fontsdir='{escape(local)}'"

def verify(spec,root,sub,duration,actual_fps):
    from film_checks import check_srt
    from qc_gate import config
    cfg=config()["rules"]["SUB.BURN_LAYOUT"]
    rows=check_srt(sub,duration)
    if any(r["status"]=="fail" for r in rows):return rows
    try:
        if not spec.get("burn_subtitles"):raise ValueError("正式字幕缺少烧录")
        rate=Fraction(str(actual_fps))
        if rate!=Fraction(str(spec["fps"])):raise ValueError("输出实测帧率与字幕配置不同")
        st=style(spec,root)
        scheduled=list(cues(Path(sub).read_text(encoding="utf-8-sig")))
        face=ImageFont.truetype(st["font_file"],st["size"])
        terms=set(spec.get("subtitle_policy",{}).get("protected_terms",[]))
        if spec.get("editorial_policy",{}).get("input"):
            from qc_gate import read
            terms.update(x["word"] for x in read(Path(root)/spec["editorial_policy"]["input"])["preparation"]["glossary"])
        previous=""
        for i,(a,b,line) in enumerate(scheduled,1):
            if any(abs(t-round(t*rate)/float(rate))>.00101 for t in (a,b)):raise ValueError(f"第 {i} 条时间未落在实际输出帧")
            if len(line.splitlines())>cfg["max_lines"] or any(face.getlength(l)+2*st["outline"]>st["width"]-2*st["margin"] for l in line.splitlines()):
                raise ValueError(f"第 {i} 条按采用字体测量超出安全区")
            for part in line.splitlines():
                if any(previous.endswith(w[:k]) and part.startswith(w[k:]) for w in terms for k in range(1,len(w))):
                    raise ValueError(f"第 {i} 条切开登记词")
                previous=part
            if b-a<cfg["min_seconds"] or len(line.replace("\n",""))/(b-a)>cfg["warn_chars_per_second"]:
                rows.append(item("SUB.READABILITY","warning",sub,dict(cue=i,start=a,end=b,text=line)))
        with tempfile.TemporaryDirectory(prefix="film-libass-") as tmp:
            filt=filter_for([(i,i+1,line) for i,(_,_,line) in enumerate(scheduled)],st,tmp)
            _,trace=run("ffmpeg","-nostdin","-v","verbose","-f","lavfi","-i",f"color=black:s={st['width']}x{st['height']}:r=1",
                        "-frames:v",len(scheduled),"-vf",filt+",bbox=min_val=32","-f","null","-")
        boxes=re.findall(r"n:(\d+).*?x1:(\d+) x2:(\d+) y1:(\d+) y2:(\d+)",trace)
        if len(boxes)!=len(scheduled):raise ValueError("实际烧录缺字面或帧数不同")
        for i,x1,x2,y1,y2 in (map(int,r) for r in boxes):
            if x1<st["margin"] or x2>=st["width"]-st["margin"] or y1<st["bottom"] or y2>=st["height"]-st["bottom"]:
                raise ValueError(f"第 {i+1} 条实际 libass 字面越过安全区")
        selections=[l.split('fontselect:',1)[1].strip() for l in trace.splitlines() if 'fontselect:' in l]
        if not selections or any("glyph 0x" in l.lower() and "not found" in l.lower() for l in trace.splitlines()):
            raise ValueError("实际字体选择缺失或发生缺字替代")
        rows.append(item("SUB.BURN_LAYOUT","pass",sub,dict(style=st,srt_sha256=digest(sub),fps=str(rate),tested_cues=len(boxes),fontselect=selections)))
    except (ValueError,RuntimeError,OSError,KeyError,ZeroDivisionError) as exc:
        rows.append(item("SUB.BURN_LAYOUT","fail",sub,str(exc)))
    return rows
