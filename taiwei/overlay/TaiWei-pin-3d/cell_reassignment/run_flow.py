#!/usr/bin/env python3
"""Reproduce the maintained launcher stage order in a fresh isolated work root."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

FLOW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLOW/'cell_reassignment/common'))
from stage_process import metadata
from time_stage import append_record, summarize
from memory_envelope import ensure_bound


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--design', required=True)
    ap.add_argument('--config2d', type=Path, help='Explicit input config; default is the upstream design config')
    ap.add_argument('--config3d', type=Path, help='Explicit input config; default is the upstream design config')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--algorithm', choices=['none'], default='none')
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--openroad',type=Path,help='Explicit target executable; the installed original is preserved')
    ap.add_argument('--final-n',type=int,default=8)
    ap.add_argument('--stop-after-postcts', action='store_true')
    args = ap.parse_args()
    if not args.design or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in args.design):ap.error('invalid design nickname')
    if args.threads<1:ap.error('threads must be positive')
    if not 1<=args.final_n<=32:ap.error('final-n must be between 1 and 32')
    ensure_bound()
    executable=str(args.openroad.resolve(strict=True)) if args.openroad else None
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, CELL_REASSIGN_RUN_ID=root.name+'_'+args.design,
               CELL_REASSIGN_PLATFORM='nangate45_3D', CELL_REASSIGN_ALGORITHM=args.algorithm,
               CELL_REASSIGN_STAGE_RECORDS=str(root/'stage_times.jsonl'),
               CELL_REASSIGN_DRT_PROFILE='v180_B', CELL_REASSIGN_EXPORT_METRICS='1')
    run_id = env['CELL_REASSIGN_RUN_ID']
    env['CELL_REASSIGN_PARENT_ID'] = run_id+'_root'
    stages = [('bootstrap', 'ord-synth', 'config2d.mk', '', ''),
              ('bootstrap', 'ord-floorplan', 'config2d.mk', '', ''),
              ('bootstrap', 'ord-io', 'config2d.mk', '', ''),
              ('bootstrap', 'ord-tier-partition', 'config2d.mk', '', '')]
    stages += [('3d', target, 'config.mk', '', '') for target in [
        'ord-pre', 'ord-3d-floorplan', 'ord-3d-io', 'ord-3d-split-net',
        'ord-place-macro-upper', 'ord-place-macro-bottom',
        'ord-3d-pdn-only-bottom', 'ord-3d-pdn-only-upper',
        'ord-place-init', 'ord-place-init-upper', 'ord-place-init-bottom']]
    iterations = int(env.get('OUTER_ITERATIONS', '1'))
    for i in range(1, iterations+1):
        stages += [('3d', 'ord-place-upper', 'config.mk', 'upper-only', str(i)),
                   ('3d', 'ord-place-bottom', 'config.mk', 'bottom-only', str(i))]
    stages += [('3d', target, 'config.mk', '', '') for target in [
        'ord-gp2lg', 'ord-legalize-upper', 'ord-legalize-bottom', 'ord-cts', 'ord-cts-post']]
    if not args.stop_after_postcts:
        stages += [('3d', 'ord-route', 'config.mk', '', ''), ('3d', 'ord-final', 'config.mk', '', '')]
    record = dict(run_id=run_id, record_id=env['CELL_REASSIGN_PARENT_ID'], parent_id='',
                  stage='flow', kind='root', platform='nangate45_3D', design=args.design,
                  algorithm=args.algorithm, iteration='', candidate_id='', command=sys.argv)
    record['started_utc'] = datetime.now(timezone.utc).isoformat()
    record['tool_executable'] = sys.executable
    start = time.monotonic()
    rc = 0
    try:
        for phase, target, config, allow_net, iteration in stages:
            stage_env = dict(env, CELL_REASSIGN_ITERATION=iteration)
            if allow_net:
                stage_env['TIER_ALLOW_NET'] = allow_net
            dirs = root/'work'
            platform = 'nangate45' if phase == 'bootstrap' else 'nangate45_3D'
            make_args = ['make', '--no-print-directory', '-C', str(FLOW),
                         'DESIGN_CONFIG='+str((args.config2d if phase == 'bootstrap' else args.config3d) or (FLOW/'designs/nangate45_3D'/args.design/config)),
                         'FLOW_HOME='+str(FLOW), 'WORK_HOME='+str(dirs),
                         'FLOW_VARIANT=migration', 'USE_FLOW=openroad', 'NUM_CORES='+str(args.threads),
                         'CELL_REASSIGN_ALGORITHM='+args.algorithm,
                         'CELL_REASSIGN_FINAL_N='+str(args.final_n),
                         'CELL_REASSIGN_DRT_PROFILE=v180_B']
            if executable:make_args.append('OPENROAD_EXE='+executable)
            for name in ['LOG', 'OBJECTS', 'REPORTS', 'RESULTS']:
                folder = {'LOG':'logs', 'OBJECTS':'objects', 'REPORTS':'reports', 'RESULTS':'results'}[name]
                make_args.append(name+'_DIR='+str(dirs/folder/platform/args.design/'migration'))
            if target == 'ord-tier-partition':
                stage_env['CELL_REASSIGN_BOOTSTRAP_COPY'] = '1'
            print('RUN_STAGE '+target+' '+platform+' iteration='+iteration, flush=True)
            with (root/(target+(('_'+iteration) if iteration else '')+'.log')).open('w') as log:
                proc = subprocess.run(make_args+[target], env=stage_env, stdout=log, stderr=subprocess.STDOUT)
            progress = dict(target=target, returncode=proc.returncode, monotonic_elapsed_s=time.monotonic()-start)
            (root/'progress.json').write_text(json.dumps(progress, indent=2)+'\n')
            if proc.returncode:
                rc = proc.returncode
                break
            if target == 'ord-cts-post':
                stage_env['CELL_REASSIGN_ENV_OUTPUT'] = str(root/'target_env.json')
                subprocess.run(make_args+['ord-cell-reassign-env'],env=stage_env,check=True)
                checkpoint = root/'B_postcts'
                checkpoint.mkdir()
                source = dirs/'results/nangate45_3D'/args.design/'migration'
                hashes = {}
                for suffix in ['def', 'v', 'sdc', 'odb']:
                    p = checkpoint/('4_cts.'+suffix)
                    shutil.copy2(source/p.name, p)
                    hashes[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
                    p.chmod(0o444)
                for p in source.glob('pin3d_split*'):
                    if p.is_file():
                        shutil.copy2(p, checkpoint/p.name)
                (checkpoint/'identity.json').write_text(json.dumps(dict(files=hashes, threads=args.threads,
                    platform='nangate45_3D', design=args.design,
                    stage='after_complete_cts_post_handoff_before_first_signal_grt'), indent=2)+'\n')
        if rc==0 and not args.stop_after_postcts and args.algorithm=='none':
            sys.path[:0]=[str(FLOW.parent/'v003_budget4/source/V003_budget4'),str(FLOW.parent/'v003_budget4/source/V003_budget4/ported/src')]
            from adapter.baseline import verify_final
            from adapter.timing import phase as host_phase
            target_env=json.loads((root/'target_env.json').read_text())['environment']
            target_env.update({k:v for k,v in env.items() if k.startswith('CELL_REASSIGN_')})
            with host_phase(target_env,'baseline_native_validity_audit',kind='parent'):
                validation=verify_final(root,target_env)
            if not validation['passed']:rc=1
    except Exception as exc:
        rc = 1
        record['error'] = repr(exc)
        raise
    finally:
        record.update(wall_s=time.monotonic()-start, status='ok' if rc == 0 else 'failed', returncode=rc)
        append_record(root/'stage_times.jsonl', record)
        summarize(root/'stage_times.jsonl', root/'stage_times.csv', root/'stage_times.json')
    return rc


if __name__ == '__main__':
    sys.exit(main())
