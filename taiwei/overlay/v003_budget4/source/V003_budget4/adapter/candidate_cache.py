"""Coalesce identical candidate implementations across independent policies."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import time
from general_reassign.common import append_jsonl, digest, write_json


def rebind(value, old, new):
    if isinstance(value,dict):return {k:rebind(v,old,new) for k,v in value.items()}
    if isinstance(value,list):return [rebind(v,old,new) for v in value]
    if isinstance(value,str) and value.startswith(old+'/'):return new+value[len(old):]
    return value


def evaluate_candidate(wf, design, design_root, pre, descriptor):
    root=Path(design_root)/'candidates'/descriptor['candidate_id']
    result_path=root/'search_result.json'
    if result_path.exists():return json.loads(result_path.read_text())
    # The implementation's complete physical inputs: full descriptor, immutable
    # feature boundary, eligible/protected sets and legalization configuration.
    # The algorithm's policy config remains separate for lineage and decisions.
    binding=dict(descriptor=descriptor,feature_boundary=wf.features['cache_key'],
        eligible=sorted(pre['descriptors']['eligible_cells']),
        protected=sorted(pre['control_scope']['protected_incident_instances']),
        ordinary_repair=wf.config['search']['ordinary_repair'])
    cache=wf.out_root.parents[2]/'fresh_candidate_cache'
    cache.mkdir(exist_ok=True)
    key=digest(binding)
    started=time.perf_counter()
    with (cache/(key+'.lock')).open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        waited=time.perf_counter()-started
        manifest=cache/(key+'.json')
        if manifest.exists():
            cached=json.loads(manifest.read_text())
            source=Path(cached['candidate_root'])
            result=json.loads((source/'search_result.json').read_text())
            assert result['status']=='complete'
            assert result['descriptor']==descriptor
            root.mkdir(parents=True,exist_ok=True)
            # Completed native handoffs are immutable. Hard links retain exact
            # bytes without rereading/copying all ODBs and report files.
            for p in source.iterdir():
                if p.name=='search_result.json':continue
                if p.is_dir():shutil.copytree(p,root/p.name,copy_function=os.link)
                else:os.link(p,root/p.name)
            result=rebind(result,str(source),str(root))
            result['lineage_fingerprint']=digest(dict(
                parent=wf.search['designs'][design]['baseline_odb']['sha256'],
                execution_config=wf.config_hash,descriptor=descriptor['descriptor_digest']))
            result['native_calls']={k:0 for k in result['native_calls']}
            result['candidate_evaluation_cache']=dict(cache_hit=True,key=key,source=str(source),
                identical_input_wait_s=waited)
            write_json(result_path,result)
            append_jsonl(Path(design_root)/'search/candidate_measurements.jsonl',result)
            hit=True
        else:
            result=wf._search_candidate_impl(design,design_root,pre,descriptor)
            if result['status']=='complete':
                write_json(manifest,dict(candidate_root=str(root),binding_sha256=key))
            hit=False
        append_jsonl(cache/'cache_events.jsonl',dict(key=key,cache_hit=hit,
            candidate=wf.config['policy_id']+':'+descriptor['candidate_id'],
            identical_input_wait_s=waited,wall_s=time.perf_counter()-started))
        return result
