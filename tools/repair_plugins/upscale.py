import argparse,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from repair_support import upscale
def main():
    p=argparse.ArgumentParser(description='生成标准1080p流水线配置，供本地渲染流程运行')
    p.add_argument('pipeline');p.add_argument('--output',required=True);p.add_argument('--dry-run',action='store_true')
    a=p.parse_args();print(upscale(a.pipeline,a.output,a.dry_run))
if __name__=='__main__':main()
