"""Run every project unittest and save case-level evidence, including failures."""
import argparse
import json
from pathlib import Path
import time
import unittest
from qc_gate import atomic

class Evidence(unittest.TextTestResult):
    def startTest(self,test):
        self.cases.append({"id":test.id(),"status":"running"})
        super().startTest(test)
    def addSuccess(self,test):
        self.cases[-1]["status"]="pass"
        super().addSuccess(test)
    def addSubTest(self,test,subtest,err):
        if err:self.cases[-1]["status"]="fail"
        super().addSubTest(test,subtest,err)
    def addFailure(self,test,err):
        self.cases[-1]["status"]="fail"
        super().addFailure(test,err)
    def addError(self,test,err):
        self.cases[-1]["status"]="error"
        super().addError(test,err)
    def addSkip(self,test,reason):
        self.cases[-1].update(status="skipped",reason=reason)
        super().addSkip(test,reason)
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.cases=[]

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report",type=Path)
    args=parser.parse_args()
    start=time.perf_counter()
    suite=unittest.defaultTestLoader.discover(str(Path(__file__).parent),"test_*.py")
    result=unittest.TextTestRunner(resultclass=Evidence).run(suite)
    ok=result.wasSuccessful() and all(c["status"]=="pass" for c in result.cases)
    from qc_gate import read,config
    matrix=read(Path(__file__).with_name("质检埋雷清单.json"))
    covered={}
    for rule,contract in matrix.items():
        scenarios={}
        for key in ("negative_case","control_case"):
            matches=[c for c in result.cases if c["id"].endswith("."+contract[key])]
            scenarios[key]=matches[0]["id"] if len(matches)==1 and matches[0]["status"]=="pass" else None
        covered[rule]={**contract,**scenarios,"verified":all(scenarios.values())}
    coverage_ok=set(covered)==set(config()["rules"]) and all(r["verified"] for r in covered.values())
    ok=ok and coverage_ok
    atomic(args.report,json.dumps(dict(ok=ok,rule_matrix=covered,seconds=round(time.perf_counter()-start,3),cases=result.cases,
        errors=[(t.id(),e) for t,e in result.errors+result.failures]),ensure_ascii=False,indent=2))
    raise SystemExit(0 if ok else 1)
