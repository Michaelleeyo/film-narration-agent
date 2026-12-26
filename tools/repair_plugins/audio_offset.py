import argparse,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from repair_support import audio_offset
def main():
    p=argparse.ArgumentParser(description='移动指定音轨，输出标准混音方案；正数延后，不改画面')
    p.add_argument('pipeline');p.add_argument('--output',required=True)
    p.add_argument('--offset',type=float,required=True);p.add_argument('--track-id',required=True)
    a=p.parse_args();audio_offset(a.pipeline,a.output,a.offset,a.track_id);print(a.output)
if __name__=='__main__':main()
