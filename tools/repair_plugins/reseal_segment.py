import argparse,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from repair_support import reseal
def main():
    p=argparse.ArgumentParser(description='生成只重编目标镜头组的标准流水线配置')
    p.add_argument('pipeline');p.add_argument('--output',required=True)
    g=p.add_mutually_exclusive_group(required=True);g.add_argument('--segment',type=int);g.add_argument('--segment-id')
    a=p.parse_args();reseal(a.pipeline,a.output,a.segment,a.segment_id);print(a.output)
if __name__=='__main__':main()
