#!/usr/bin/env python3
"""Check English-only upload contents, hashes, table coverage and metrics."""
import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
from common import REPO, read, sha

CJK=re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')
TEXT={'.py','.tcl','.cpp','.cc','.c','.h','.hpp','.i','.sh','.md','.json','.csv','.tsv','.txt','.mk','.patch','.tex','.toml','.yaml','.yml','.cmake'}

def check(root,data=None,hashes=True,data_manifest=None):
    errors=[];catalog=read(root/'designs.json')['designs'];ppa=read(root/'results/ppa.json')
    if Counter(r['flow']for r in catalog)!={'open3dbench':12,'taiwei':42}:errors.append('Invalid flow/design coverage')
    keys={(r['flow'],r['design'])for r in catalog}
    if keys!={(r['flow'],r['design'])for r in ppa}or len(ppa)!=54:errors.append('PPA/design mismatch')
    for row in ppa:
        for k in ['wns_baseline','wns_ours','tns_baseline','tns_ours','baseline_drc_full','ours_drc_full']:
            if not isinstance(row[k],(int,float))or not math.isfinite(row[k]):errors.append('Missing/nonfinite metric: '+str((row['flow'],row['design'],k)))
    for p in root.rglob('*'):
        if any(x in p.parts for x in ['.git','__pycache__','build']):continue
        if CJK.search(p.name)or not p.name.isascii():errors.append('Non-ASCII filename: '+str(p.relative_to(root)))
        if not p.is_file():continue
        fixture=p.suffix=='.def'and'openroad-overlay'in p.parts and'test'in p.parts and p.stat().st_size<100000
        if (p.suffix in ['.log','.rpt','.odb','.def','.spef','.gz','.zst','.so','.a','.o','.pyc']and not fixture)or p.name=='tree_server':errors.append('Non-source artifact in GitHub package: '+str(p.relative_to(root)));continue
        if p.suffix in TEXT or p.name in ['LICENSE','NOTICE','Makefile','CMakeLists.txt']:
            s=p.read_text(encoding='utf-8')
            if CJK.search(s):errors.append('Chinese text: '+str(p.relative_to(root)))
            if re.search(r'/home/[A-Za-z0-9_.-]+',s):errors.append('Personal absolute path: '+str(p.relative_to(root)))
            if p.suffix=='.py':
                try:ast.parse(s,filename=str(p))
                except SyntaxError as e:errors.append(str(e))
    table=[l.split('&')for l in(root/'results/result_table_revised_v3.tex').read_text().splitlines()if l.startswith('\\textsf{')]
    for i,cells in enumerate(table):
        flow='open3dbench'if i<12 else'taiwei';name=re.search(r'\\textsf\{([^}]+)\}',cells[0])[1].replace('\\_','_')
        row=next(r for r in ppa if r['flow']==flow and r['design']==name)
        fields={3:'wns_baseline',4:'wns_ours',6:'wns_improve_percent',8:'tns_baseline',9:'tns_ours',11:'tns_improve_percent',12:'power_improve_percent',13:'area_improve_percent',14:'drc_improve_percent'}if flow=='open3dbench'else{2:'wns_baseline',3:'wns_ours',4:'wns_improve_percent',5:'tns_baseline',6:'tns_ours',7:'tns_improve_percent',8:'power_improve_percent',9:'area_improve_percent',10:'drc_improve_percent'}
        for column,key in fields.items():
            m=re.search(r'([-+]?\d+\.\d+)([KM]?)',cells[column]);scale={'':1,'K':1000,'M':1000000}[m[2]]
            if abs(row[key]-float(m[1])*scale)>.005*scale+1e-9:errors.append('TeX mismatch: '+name+' '+key)
    manifest=root/'SHA256SUMS'
    if hashes and manifest.exists():
        for line in manifest.read_text().splitlines():
            if not line.strip():continue
            expected,name=line.split('  ',1);p=root/name
            if not p.is_file()or sha(p)!=expected:errors.append('File checksum differs: '+name)
    if data:
        manifest=data_manifest or data/'FILES.json'
        if not manifest.is_file():
            errors.append('Dataset file list missing; download FILES.json from Zenodo and pass --data-manifest')
            return errors
        for r in read(manifest)['files']:
            p=data/r['path']
            if not p.is_file()or p.stat().st_size!=r['bytes']:errors.append('Missing data: '+r['path'])
            elif hashes and sha(p)!=r['sha256']:errors.append('Data identity differs: '+r['path'])
    return errors

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data-root',type=Path)
    p.add_argument('--data-manifest',type=Path,help='Zenodo FILES.json; defaults to DATA_ROOT/FILES.json')
    p.add_argument('--quick',action='store_true');a=p.parse_args()
    errors=check(REPO,a.data_root,not a.quick,a.data_manifest)
    print(json.dumps(dict(passed=not errors,errors=errors,case_count=54),indent=2))
    raise SystemExit(bool(errors))

if __name__=='__main__':main()
