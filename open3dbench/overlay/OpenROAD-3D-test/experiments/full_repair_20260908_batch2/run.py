#!/usr/bin/env python3
"""Three concurrent designs; exactly one full setup repair call per tier."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
import math
import re
from pathlib import Path
import shutil
import time
import traceback
import runtime as r
from results import Ledger, METRICS, timing_gate

TIMING = ('max_tns_ns','max_wns_ns','min_tns_ns','min_wns_ns')


def placement_sta(flow, design, odb, sdc, dest):
    dest.mkdir(parents=True)
    r.make(flow, design, ['legal-placement-sta'], dest/'sta.log', {
        'LEGAL_SCRIPT_DIR': str(r.HERE), 'LEGAL_INPUT_DB': str(odb),
        'LEGAL_INPUT_SDC': str(sdc), 'LEGAL_REPORT_DIR': str(dest)})
    metrics = r.read_metrics(dest/'metrics.tsv')
    if json.loads((dest/'units.json').read_text()).get('time') != 'ns':
        raise RuntimeError('Placement STA units are not ns')
    if any(not math.isfinite(v) for v in metrics.values()):
        raise RuntimeError('Nonfinite placement STA metric')
    return metrics


def grt_sta(design, odb, sdc, dest):
    from backend.screen import global_route_screen
    result = global_route_screen(odb, sdc, design, dest, r.BINARY,
                                 reference_odb=r.source_input(design)[0])
    if result['status'] != 'passed':
        raise RuntimeError('Fresh GRT screening failed: '+str(dest/'status.json'))
    return result['metrics']


def route(design, branch, odb, sdc, dest, ledger, extra=None):
    from backend.evaluate import evaluate
    ledger.update(design, branch, status='routing_iter5', **(extra or {}))
    try:
        status = evaluate(odb, sdc, design, dest, r.BINARY,
                          reference_odb=r.source_input(design)[0])
        metrics = json.loads((dest/'metrics.json').read_text())
        numbers = {k: metrics[k] for k in METRICS if metrics.get(k) is not None}
        ledger.update(design, branch, status=status['status'],
                      legal=metrics.get('legal', False), **numbers,
                      reason=';'.join(status.get('failure_reasons', [])) or status.get('traceback', ''),
                      evidence=str(dest/'status.json'))
    except Exception:
        status = {'status':'failed', 'traceback':traceback.format_exc()}
        ledger.update(design,branch,status='failed',legal=False,reason=status['traceback'])
    print(f'{design} {branch} final backend: {status["status"]}', flush=True)
    return status


def design_edits(initial, final):
    edits = []
    for name in sorted(initial['instances'].keys() | final['instances'].keys()):
        old, new = initial['instances'].get(name), final['instances'].get(name)
        if old == new:
            continue
        displacement = sum(abs(x-y) for x,y in zip(old['xy'],new['xy']))/initial['dbu'] if old and new else 0
        edits.append({'kind':'instance', 'name':name, 'before':old, 'after':new,
                      'displacement_um':displacement,
                      'action':'inserted' if old is None else 'removed' if new is None else 'changed'})
    for name in sorted(initial['nets'].keys() | final['nets'].keys()):
        old, new = initial['nets'].get(name), final['nets'].get(name)
        canonical=lambda net: {**net,'pins':sorted(net['pins'],key=lambda pin:json.dumps(pin,sort_keys=True))} if net is not None else None
        if canonical(old) != canonical(new):
            edits.append({'kind':'net', 'name':name, 'before':old, 'after':new,
                          'action':'inserted' if old is None else 'removed' if new is None else 'rewired'})
    return edits


def native_operations(log):
    text=log.read_text() if log.exists() else ''
    patterns={'inserted_buffers':r'\[INFO RSZ-00(?:40|45)\] Inserted (\d+) buffers',
              'resize_operations':r'\[INFO RSZ-0041\] Resized (\d+) instances',
              'pin_swap_operations':r'\[INFO RSZ-0043\] Swapped pins on (\d+) instances',
              'cloned_gates':r'\[INFO RSZ-0049\] Cloned (\d+) instances',
              'removed_buffers':r'\[INFO RSZ-0059\] Removed (\d+) buffers'}
    result={k:sum(map(int,re.findall(pattern,text))) for k,pattern in patterns.items()}
    result['capacity_rejection_log_counts']={code:len(re.findall(r'\[INFO RSZ-'+code+r'\]',text)) for code in ('1001','1003','1004','1005')}
    return result


def invocation_count(log):
    return sum(line.startswith('LEGAL_REPAIR_INVOKE ') for line in log.read_text().splitlines()) if log.exists() else 0


def build_repair(design, job, ledger, route_pool, config):
    import physical
    source, sdc = r.source_input(design)
    job.mkdir(parents=True)
    clocks = config['designs'][design]['clock_nets']
    caps = config['designs'][design]['capacity_limits']
    budget = config['designs'][design]['cell_displacement_um']
    args = dict(binary=r.BINARY, image=r.IMAGE, capacity_limits=caps, clock_nets=clocks)
    futures = []
    try:
        seed = job/'S.odb'
        _, seed_report = physical.prepare_seed(source, seed, job/'seed_audit',
                                                hbt_max_displacement_um=10, **args)
        r.write_json(job/'seed_status.json', seed_report)
        if not seed_report['after']['passed']:
            raise RuntimeError('Original input cannot form legal shared seed within budget')
        initial = physical.inventory(seed,job/'seed_inventory',binary=r.BINARY,image=r.IMAGE)
        max_area = {t:seed_report['after']['tiers'][t]['die_area_um2']*caps[t] for t in caps}
        shared = {'hbt_moved':len(seed_report['moves']),
                  'hbt_total_displacement_um':sum(m['manhattan_um'] for m in seed_report['moves']),
                  'shared_seed_orientation_fixes':seed_report.get('orientation_change_count',0)}
        futures.append(route_pool.submit(route, design, 'A', seed, sdc, job/'A', ledger,
                       {**shared,'resized_cells':0,'inserted_cells':0,'removed_buffers':0,
                        'cloned_gates':0,'inserted_buffers':0,'rewired_nets':0,
                        'pin_swap_operations':0,'native_resize_operations':0,'stage_movement_total_um':0,
                        'moved_cells':0,'total_displacement_um':0}))
        flow = r.prepare_flow(job/'repair_flow', design)
        current = seed
        base_placement = placement_sta(flow, design, current, sdc, job/'S_sta')
        base_grt = grt_sta(design, current, sdc, job/'S_grt')
        stages = []
        for tier in ('bottom', 'upper'):
            trial = job/tier
            trial.mkdir()
            report = trial/'repair_report'
            report.mkdir()
            raw, legal = trial/'raw.odb', trial/'legal.odb'
            record = {'tier': tier, 'status': 'running', 'input': r.artifact(current),
                      'repair_timing_invocations': 0, 'hold_repair_invocations': 0,
                      'area_limits_um2':max_area, 'base_placement':base_placement,'base_grt':base_grt}
            r.write_json(trial/'status.json', record)
            try:
                # Exactly one invocation; a rejected tier is not retried.
                r.make(flow, design, ['legal-repair'], trial/'repair.log', {
                    'LEGAL_SCRIPT_DIR': str(r.HERE), 'LEGAL_INPUT_DB': str(current),
                    'LEGAL_INPUT_SDC': str(sdc), 'LEGAL_REPORT_DIR': str(report),
                    'LEGAL_TIER': tier, 'LEGAL_OUTPUT_DB': str(raw),
                    'LEGAL_CLOCK_NETS':' '.join(clocks),
                    'LEGAL_BOTTOM_MAX_AREA_UM2':max_area['bottom'],
                    'LEGAL_UPPER_MAX_AREA_UM2':max_area['upper']})
                physical.legalize(raw, legal, current, trial/'legalization',
                                  max_displacement_um=budget, **args)
                legality = json.loads((trial/'legalization/legalization.json').read_text())
                record['legality'] = legality
                if not legality['after']['passed']:
                    raise RuntimeError('Bounded physical legalization failed')
                candidate = physical.inventory(legal,trial/'candidate_inventory',binary=r.BINARY,image=r.IMAGE)
                changes = design_edits(initial,candidate)
                r.write_json(trial/'cumulative_modifications.json',changes)
                if any(e.get('displacement_um',0)>budget+1e-9 for e in changes):
                    raise RuntimeError('Cumulative displacement from shared seed exceeds design budget')
                after_placement = placement_sta(flow, design, legal, sdc, trial/'fresh_sta')
                record['placement_diagnostic'] = timing_gate(base_placement, after_placement)
                after_grt = grt_sta(design, legal, sdc, trial/'fresh_grt')
                gate = timing_gate(base_grt, after_grt)
                record.update(timing_gate=gate, candidate_placement=after_placement,candidate_grt=after_grt)
                if not gate['passed']:
                    raise RuntimeError('Fresh global-route setup/hold regression')
                current, base_placement, base_grt = legal, after_placement, after_grt
                record.update(status='accepted', output=r.artifact(current))
            except Exception:
                record.update(status='rejected_rolled_back', traceback=traceback.format_exc())
                try:
                    rollback = placement_sta(flow, design, current, sdc, trial/'rollback_sta')
                    rollback_grt = grt_sta(design, current, sdc, trial/'rollback_grt')
                    record.update(rollback_placement=rollback,rollback_grt=rollback_grt)
                    if any(not math.isfinite(repeated[k]) or abs(repeated[k]-original[k]) > config['tolerance_ns']
                           for repeated,original in ((rollback,base_placement),(rollback_grt,base_grt)) for k in TIMING):
                        raise RuntimeError('Fresh rollback STA failed to reproduce input')
                except Exception:
                    record.update(status='rollback_failed', rollback_traceback=traceback.format_exc())
                    raise
            finally:
                record['repair_timing_invocations'] = invocation_count(trial/'repair.log')
                record['native_operation_summary'] = native_operations(trial/'repair.log')
                r.write_json(trial/'status.json', record)
            if record['repair_timing_invocations'] != 1:
                raise RuntimeError('Tier did not execute exactly one repair invocation; inspect development/runtime error')
            stages.append(record)
            print(f'{design} {tier}: {record["status"]}', flush=True)
        final = job/'B.odb'
        shutil.copy2(current, final)
        final_data = physical.inventory(final,job/'final_inventory',binary=r.BINARY,image=r.IMAGE)
        edits = design_edits(initial,final_data)
        r.write_json(job/'all_modifications.json',edits)
        inst_edits=[e for e in edits if e['kind']=='instance']
        actions={}
        for stage in stages:
            if stage['status']!='accepted': continue
            with (job/stage['tier']/'repair_report/instance_changes.tsv').open() as f:
                for e in csv.DictReader(f,delimiter='\t'):
                    actions[bytes.fromhex(e['instance_hex']).decode()]=e['action']
        inserted=[e for e in inst_edits if e['action']=='inserted']
        inserted_origins={}
        all_stage_moves=[]
        for stage in stages:
            if stage['status']!='accepted': continue
            legal_report=stage['legality']
            inserted_origins.update({v['name']:v['xy'] for v in legal_report['inserted']})
            all_stage_moves.extend(dict(tier_stage=stage['tier'],phase=phase,**v)
                for phase in ('repair_moves','legalization_moves') for v in legal_report.get(phase,[]))
        for e in inserted:
            if e['name'] not in inserted_origins:
                raise RuntimeError('Missing raw insertion location: '+e['name'])
            e['displacement_um']=sum(abs(a-b) for a,b in zip(inserted_origins[e['name']],e['after']['xy']))/initial['dbu']
            e['displacement_anchor']='raw insertion location'
        r.write_json(job/'all_modifications.json',edits)
        r.write_json(job/'all_stage_moves.json',all_stage_moves)
        extra = {**shared,
                 'pin_swap_operations':sum(v['native_operation_summary']['pin_swap_operations'] for v in stages if v['status']=='accepted'),
                 'native_resize_operations':sum(v['native_operation_summary']['resize_operations'] for v in stages if v['status']=='accepted'),
                 'stage_movement_total_um':sum(v['manhattan_um'] for v in all_stage_moves),
                 'resized_cells':sum(bool(e['before'] and e['after'] and e['before']['master']!=e['after']['master']) for e in inst_edits),
                 'inserted_cells':len(inserted),
                 'inserted_buffers':sum(actions.get(e['name'])=='inserted_buffer' for e in inserted),
                 'cloned_gates':sum(actions.get(e['name'])=='cloned_gate' for e in inserted),
                 'removed_buffers':sum(e['action']=='removed' for e in inst_edits),
                 'rewired_nets':sum(e['kind']=='net' for e in edits),
                 'moved_cells':sum(e['displacement_um']>0 for e in inst_edits),
                 'total_displacement_um':sum(e['displacement_um'] for e in inst_edits)}
        r.write_json(job/'repair_status.json', {'status':'complete', 'stages':stages,
            'output':r.artifact(final), 'accepted_modifications':extra,
            'once_per_tier': all(s['repair_timing_invocations']==1 for s in stages)})
        futures.append(route_pool.submit(route, design, 'B', final, sdc, job/'B', ledger,extra))
        return futures
    except Exception:
        error = traceback.format_exc()
        r.write_json(job/'failure.json', {'traceback':error})
        for branch in ('A','B'):
            if ledger.rows[design,branch]['status']=='pending':
                ledger.update(design,branch,status='blocked_input_or_repair',legal=False,reason=error)
        print(design, error, flush=True)
        return futures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', default='run1')
    args = parser.parse_args()
    if Path(args.run_id).name != args.run_id:
        parser.error('run-id must be one directory component')
    first_verification = r.FIRST_RUN/'verification.json'
    if not first_verification.exists() or not (r.FIRST_RUN/'completion.json').exists():
        raise RuntimeError('Finish and finalize all three first-batch designs before starting this batch')
    prior = json.loads(first_verification.read_text())
    if not prior.get('all_sources_unchanged') or any(v['status']!='passed' for v in prior['repeat_sta']):
        raise RuntimeError('First-batch verification is incomplete')
    out = r.HERE/'runs'/args.run_id
    out.mkdir(parents=True, exist_ok=False)
    if r.sha(r.BINARY) != r.BINARY_SHA:
        raise RuntimeError('Frozen binary SHA mismatch')
    import physical
    config = {'schema_version':2, 'started_unix':time.time(), 'binary':r.artifact(r.BINARY),
              'build_manifest':r.artifact(r.HERE/'bin/build_manifest.json'),
              'first_batch_verification':r.artifact(first_verification),
              'source_discovery':r.artifact(r.DISCOVERY),
              'shared_csv_directory':str(r.SHARED_RESULTS),
              'image':r.IMAGE, 'threads_per_repair':1, 'threads_per_route':8,
              'parallel_designs':3, 'parallel_routes':6, 'route_end_iter':5, 'route_seed':0,
              'tier_order':['bottom','upper'], 'repair_calls_per_tier':1,
              'repair_mode':'full_setup_with_protected_HBT_boundaries', 'max_passes_per_call':10000,
              'repair_command':'repair_timing -setup -repair_tns 100 -max_passes 10000 -verbose',
              'enabled_operations':['sizing','buffering','buffer_removal','pin_swap','gate_cloning','last_gasp'],
              'skip_options':[], 'hold_repair_calls':0,
              'candidate_acceptance':'fresh GRT setup and hold nonregression after bounded physical legalization',
              'placement_timing':'diagnostic only', 'final_timing':'detailed wires OpenRCX and independent STA',
              'drc_policy':'report only, including shorts; excluded from PPA comparison gate by user request',
              'cell_reassignment':False, 'additional_false_paths':[],
              'input_hbt_policy':'original greedy first; bounded local neighbor-chain fallback on failure; original 10um cap',
              'placement_search_policy':'unchanged candidate positions, ordering and budgets; indexed queries',
              'hbt_grid':None, 'hbt_size_um':1, 'hbt_spacing_um':1,
              'hbt_boundary_spacing_um':1, 'hbt_displacement_um':10,
              'tolerance_ns':1e-6, 'designs':{}}
    catalog = json.loads((r.OLD.parent/'seed_catalog.json').read_text())['designs']
    discovery = json.loads(r.DISCOVERY.read_text())['designs']
    for design in r.DESIGNS:
        source,sdc = r.source_input(design)
        if r.sha(source)!=discovery[design]['source_odb']['sha256'] or r.sha(sdc)!=discovery[design]['source_sdc']['sha256']:
            raise RuntimeError('Original input hash changed: '+design)
        config['designs'][design] = {'source_odb':r.artifact(source),'sdc':r.artifact(sdc),
            'clock_nets':catalog[design]['public_clock_nets'],
            'displacement_policy_source':discovery[design]['suggested_repair_displacement_basis'],
            'original_DPL_max_displacement_um':discovery[design]['original_DPL_max_displacement_um'],
            'capacity_limits':physical.capacity_source(design)['limits'],
            'capacity_source':physical.capacity_source(design),
            'cell_displacement_um':50,
            'cell_displacement_policy':'same 50um experiment cap as prior refinement run_specs; original DPL cap is 300um'}
    files=[p for pattern in ('*.py','*.tcl','*.mk') for p in r.HERE.glob(pattern)]
    files += [p for p in (r.HERE/'backend').iterdir() if p.is_file()]
    config['scripts'] = [r.artifact(p) for p in sorted(files)]
    config['native_source_files'] = json.loads((r.HERE/'bin/build_manifest.json').read_text())['source_files']
    config['source_orientation_policy'] = 'mandatory repair row/site orientation on shared S; preserve ordinary cell XY and all connections'
    r.write_json(out/'config.json',config)
    ledger = Ledger(out,r.DESIGNS)
    routes = []
    with ThreadPoolExecutor(max_workers=6) as route_pool:
        with ThreadPoolExecutor(max_workers=3) as build_pool:
            builds = [build_pool.submit(build_repair,d,out/d,ledger,route_pool,config) for d in r.DESIGNS]
            for build in as_completed(builds):
                routes.extend(build.result())
        for finished in as_completed(routes):
            try: finished.result()
            except Exception: print(traceback.format_exc(),flush=True)
    r.write_json(out/'completion.json',{'finished_unix':time.time(),'results':list(ledger.rows.values())})
    print(out/'comparison.csv',flush=True)


if __name__ == '__main__':
    main()
