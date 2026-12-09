#!/usr/bin/env python3
"""Check candidate selection from the supplied compact result records."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from common import REPO, read

def main():
    source={
      'open3dbench':REPO/'native/source/v180/src/general_reassign/selection.py',
      'taiwei':REPO/'taiwei/overlay/v003_budget4/source/V003_budget4/ported/src/general_reassign/selection.py'}
    mods={}
    for name,p in source.items():
        spec=importlib.util.spec_from_file_location(name+'_selection',p);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);mods[name]=m
    allc=read(REPO/'results/candidates.json');rows=read(REPO/'results/ppa.json');errors=[];replayed=0;saved=0
    for r in rows:
        cs=deepcopy([c for c in allc if c['flow']==r['flow']and c['design']==r['design']])
        if r['selection_origin']=='reused_development_result':
            saved+=1
            if len(cs)!=1 or cs[0]['candidate_id']!=r['candidate_id']:errors.append(r['design']+': saved candidate identity differs')
            continue
        baseline=dict(setup_wns_ns=r['wns_baseline'],setup_tns_ns=r['tns_baseline'],power_total_w=r['baseline_power_w'],design_area_um2=r['baseline_area_um2'])
        mod=mods[r['flow']];decision=mod.select_portfolio(baseline,cs,n=8)
        original=[c['candidate_id']for c in cs if c.get('original_selected')]
        if original!=([decision['best_eligible_candidate_id']]if decision['best_eligible_candidate_id']else[]):errors.append(r['design']+': original selection differs')
        valid=[c for c in cs if c['status']=='complete'and c.get('physical_passed')and c.get('timing_passed')]
        chosen=decision['best_eligible_candidate_id']or sorted(valid,key=mod.ranking_key)[0]['candidate_id']
        if chosen!=r['candidate_id']:errors.append(r['design']+': paper selection differs')
        replayed+=1
    print(json.dumps(dict(passed=not errors,replayed_controller_cases=replayed,saved_candidate_cases=saved,errors=errors),indent=2))
    raise SystemExit(bool(errors))

if __name__=='__main__':main()
