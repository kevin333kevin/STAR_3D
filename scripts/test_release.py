#!/usr/bin/env python3
"""Run source regressions in an isolated interpreter; logs stay outside release."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from common import REPO, read

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,required=True,help='Local test outputs outside the upload package')
    p.add_argument('--native-helper',type=Path,default=REPO/'native/source/v180/src/general_reassign/electrical/tree_server')
    a=p.parse_args();out=a.out.resolve()
    if out.is_relative_to(REPO):p.error('Use a test output directory outside the upload package')
    out.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',PYTHONHASHSEED='0',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    env.pop('PYTHONPATH',None)
    cases=read(REPO/'native/tests/tree_golden.json')['cases']
    requests=''.join(' '.join(map(str,[len(c['points']),c['driver']]+[v for point in c['points']for v in point]))+'\n'for c in cases)
    native=subprocess.run([str(a.native_helper.resolve(strict=True))],input=requests,text=True,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60,env=env)
    native_lines=native.stdout.splitlines()
    golden_passed=(native.returncode==0 and len(native_lines)==len(cases)and
        all(list(map(int,line.split()))==case['expected']for line,case in zip(native_lines,cases)))
    src=REPO/'native/source/v180/src'
    code='import sys,unittest;sys.path[:0]=[sys.argv[1],sys.argv[2]];s=unittest.defaultTestLoader.discover(sys.argv[1]+"/general_reassign/tests",top_level_dir=sys.argv[1]);r=unittest.TextTestRunner(verbosity=1).run(s);print("TEST_COUNTS="+str((r.testsRun,len(r.failures),len(r.errors),len(r.skipped))));sys.exit(not r.wasSuccessful())'
    with (out/'v180.log').open('w')as f:
        result=subprocess.run([sys.executable,'-B','-c',code,str(src),str(src.parent)],stdout=f,stderr=subprocess.STDOUT,env=env)
    lines=(out/'v180.log').read_text().splitlines();counts=next((l.split('=',1)[1]for l in lines if l.startswith('TEST_COUNTS=')),None)
    summary=dict(suite='v180',passed=result.returncode==0 and golden_passed,counts=counts,returncode=result.returncode,
        tree_golden_cases=len(cases),tree_golden_passed=golden_passed)
    (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n');print(json.dumps(summary))
    if result.returncode:print('\n'.join(lines[-90:]))
    raise SystemExit(not summary['passed'])

if __name__=='__main__':main()
