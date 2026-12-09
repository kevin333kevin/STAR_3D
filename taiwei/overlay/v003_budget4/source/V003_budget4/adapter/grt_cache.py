"""Deduplicate identical native GRT inputs within this fresh single-design run."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import time

from general_reassign.common import artifact, digest, sha256, verify_artifact, write_json, append_jsonl
from .timing import phase


def evaluate_grt(workflow, runner, root, env):
    root=Path(root)
    results=Path(env['RESULTS_DIR'])
    # out_root is .../<design>/policies/<policy>. A cache is scoped to this
    # invocation and its early measurements.
    cache_root=workflow.out_root.parents[2]/'fresh_grt_cache'
    cache_root.mkdir(exist_ok=True)
    # Complete actual inputs, including netlist and DEF ordering, must match.
    # All workers share one validated tool/model/flow environment and scripts.
    inputs={n:sha256(results/n) for n in
        ('4_cts.def','4_cts.v','4_cts.sdc','pin3d_split_manifest.list')}
    binding=dict(inputs=inputs,baseline=workflow.search['designs'][workflow.designs[0]]['baseline_odb']['sha256'],
        grt_script=sha256(workflow.common/'global_route_with_inventory.tcl'),
        threads=env['NUM_CORES'])
    key=digest(binding)
    cache=cache_root/key
    cache.mkdir(exist_ok=True)
    start=time.perf_counter()
    with (cache/'lock').open('a+') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        waited=time.perf_counter()-start
        manifest_path=cache/'complete.json'
        hit=manifest_path.exists()
        with phase(env,'candidate_grt_cache',kind='parent'):
            if hit:
                manifest=json.loads(manifest_path.read_text())
                assert manifest['binding']==binding
                for item in manifest['artifacts']:
                    verify_artifact(item)
                for directory in ('results','reports'):
                    shutil.copytree(cache/directory,Path(env[directory.upper()+'_DIR']),dirs_exist_ok=True)
                shutil.copy2(cache/'grt_inventory.log',env['TARGET_INVENTORY'])
            else:
                runner.run(workflow.common/'global_route_with_inventory.tcl',root,
                    label='candidate_original_grt_sta',environment=env)
                # Cache only successful native calls and complete outputs.
                for required in ('5_1_grt.odb','5_1_grt.sdc','route.guide'):
                    assert (results/required).is_file(), required
                for directory in ('results','reports'):
                    shutil.copytree(Path(env[directory.upper()+'_DIR']),cache/directory,
                        ignore=(lambda path,names: [n for n in names if n in inputs]) if directory=='results' else None)
                shutil.copy2(env['TARGET_INVENTORY'],cache/'grt_inventory.log')
                artifacts=[artifact(p,kind='fresh_native_grt_cache',key=str(p.relative_to(cache)))
                    for p in sorted(cache.rglob('*')) if p.is_file() and p.name!='lock']
                write_json(manifest_path,dict(binding=binding,artifacts=artifacts,producer=str(root)))
        record=dict(cache_key=key,cache_hit=hit,identical_input_wait_s=waited,
            wall_s=time.perf_counter()-start,candidate=env['CELL_REASSIGN_CANDIDATE_ID'],pid=os.getpid())
        append_jsonl(cache_root/'cache_events.jsonl',record)
        return record
