#!/usr/bin/env python3
"""Fresh TaiWei budget4 search, frozen finals, selection and evaluated handoff."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
import fcntl
import importlib.util
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from budget4_runtime import (VERSION, POLICIES, artifact, checked_frozen, commit_handoff,
    digest, effective_config, read, refuse_unfinished_dispatch, saved_root, sha,
    try_saved_route, validate_receipt, write)
from budget4_runtime import verify_file

PACKAGE = Path(__file__).resolve().parent
SOURCE = PACKAGE / 'source/V003_budget4'
SLICE = 'taiwei-budget4-portable.slice'
MEMORY_MAX = 128_000_000_000
OUT = BASE = FEATURES = DATA = DESIGN = INVOCATION = None


def ensure_bound():
    """Use one shared runtime-only 128 GB slice and prohibit swap."""
    if os.environ.get('PYTHONHASHSEED') != '0':
        os.execve(sys.executable, [sys.executable, '-B', str(Path(__file__).resolve()), *sys.argv[1:]],
                  dict(os.environ, PYTHONHASHSEED='0'))
    unified = next((line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines()
                    if line.startswith('0::')), None)
    if unified:
        current = Path('/sys/fs/cgroup' + unified)
        for path in (current, *current.parents):
            if path.name == SLICE:
                maximum = (path / 'memory.max').read_text().strip()
                if maximum == 'max' or int(maximum) > MEMORY_MAX or (path / 'memory.swap.max').read_text().strip() != '0':
                    raise ValueError('budget4 slice must be bounded to 128 GB with swap disabled')
                return
    subprocess.run(['systemctl', '--user', 'set-property', '--runtime', SLICE,
                    'MemoryMax=' + str(MEMORY_MAX), 'MemorySwapMax=0'], check=True)
    command = ['systemd-run', '--user', '--scope', '--quiet', '--slice=' + SLICE,
               '--property=MemoryMax=' + str(MEMORY_MAX), '--property=MemorySwapMax=0',
               sys.executable, '-B', str(Path(__file__).resolve()), *sys.argv[1:]]
    raise SystemExit(subprocess.run(command, env=dict(os.environ, PYTHONHASHSEED='0')).returncode)


def load_engine():
    sys.path[:0] = [str(SOURCE / 'ported/src'), str(SOURCE / 'ported'), str(SOURCE), str(SOURCE / 'common')]
    spec = importlib.util.spec_from_file_location('budget4_source_entry', SOURCE / 'run.py')
    entry = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = entry
    spec.loader.exec_module(entry)
    return entry


@contextmanager
def immediate_reservation(self, owner, **kwargs):
    """The single-design controller bounds concurrency inside the shared slice."""
    record = dict(owner=owner, pid=os.getpid(), started_unix=time.time(),
                  queue_wait_s=0.0, resource_policy='portable_single_design_cgroup')
    try:
        yield record
    finally:
        record['occupied_wall_s'] = time.time() - record['started_unix']
        fd = os.open(str(OUT / 'reservations.jsonl'), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            import json
            os.write(fd, (json.dumps(record) + '\n').encode())
        finally:
            os.close(fd)


def invocation_identity(config, baseline, input_identity, routing_workers, histories):
    files = {str(p.relative_to(SOURCE)): sha(p) for p in sorted(SOURCE.rglob('*'))
             if p.is_file() and (p.suffix in {'.py', '.tcl', '.cpp'} or p.name == 'tree_server')}
    return dict(version=VERSION, baseline_run=str(baseline), baseline_inputs=input_identity,
                baseline_metrics=artifact(baseline / 'B_final/metrics.json'),
                baseline_validation=artifact(baseline / 'B_final/validation.json'),
                config=config, routing_workers=routing_workers,
                source_files=files, runner_sha256=sha(Path(__file__)),
                runtime_sha256=sha(PACKAGE / 'budget4_runtime.py'),
                terminal_reader_sha256=sha(PACKAGE / 'early_terminal_slots.py'),
                python=artifact(Path(sys.executable).resolve()), python_version=sys.version,
                python_hash_seed=os.environ.get('PYTHONHASHSEED'),
                saved_runs=[dict(root=str(h), features=artifact(h / 'features/features.json'),
                                 report=artifact(h / DESIGN / 'final_report.json')) for h in histories])


def configure_environment(baseline):
    from adapter.features import load_environment
    env = load_environment(baseline)
    if env['PLATFORM'] != 'nangate45_3D' or int(env['NUM_CORES']) not in (8, 16):
        raise ValueError('budget4 requires homogeneous nangate45_3D and 8 or 16 native threads')
    for key in list(env):
        if key.startswith('CELL_REASSIGN_'):
            del env[key]
    for key in list(os.environ):
        if key.startswith('CELL_REASSIGN_'):
            del os.environ[key]
    env.update(CELL_REASSIGN_RUN_ID=OUT.name + '_' + DESIGN + '_budget4',
               CELL_REASSIGN_STAGE_RECORDS=str(OUT / 'stage_times.jsonl'),
               CELL_REASSIGN_PARENT_ID='', CELL_REASSIGN_ALGORITHM=VERSION,
               CELL_REASSIGN_DESIGN=DESIGN)
    os.environ.update({k: v for k, v in env.items() if k.startswith('CELL_REASSIGN_')})
    return env


def binding_for(policy, frozen):
    return dict(invocation=INVOCATION, frozen=digest(frozen), policy=policy)


def receipt_path(policy, cid):
    return OUT / 'route_records' / (policy + '__' + cid + '.json')


def finish_fresh(policy, frozen, result, elapsed=None, recovered=False):
    qualified = policy + ':' + frozen['candidate_id']
    result = dict(result, candidate_id=qualified)
    record = dict(qualified_candidate_id=qualified, evaluation_kind='new_drt',
                  new_drt_calls=result['actual_route_calls']['detailed_route'],
                  binding=binding_for(policy, frozen), result=result,
                  wall_s=elapsed, runtime_interrupted=recovered)
    validate_receipt(record, qualified, record['binding'])
    write(receipt_path(policy, frozen['candidate_id']), record)
    return record


def fresh_route(task):
    from adapter.workflow import TargetWorkflow
    policy, frozen = task
    policy_root = BASE / DESIGN / 'policies' / policy
    wf = TargetWorkflow(out_root=policy_root, config_path=policy_root / 'config.json',
                        design=DESIGN, features=FEATURES, resource_root=OUT / 'resource_manager')
    pre = dict(data=DATA, control_scope=read(policy_root / 'search/control_scope.json'),
               preflight=read(policy_root / 'search/preflight.json'))
    started = time.perf_counter()
    result = wf._final_candidate(DESIGN, policy_root, pre, frozen)
    return finish_fresh(policy, frozen, result, elapsed=time.perf_counter() - started)


def run_early(entry, config, baseline, env):
    from adapter import features, native
    from adapter.route_audit import route_calls
    from adapter.timing import phase
    from early_terminal_slots import read_terminal_slots
    original = native.TargetRunner.run_command

    def no_drt(self, command, work, **kwargs):
        if any(Path(str(arg)).name == 'detail_route.tcl' for arg in command):
            raise ValueError('DRT is forbidden before portfolio freeze')
        return original(self, command, work, **kwargs)

    native.TargetRunner.run_command = no_drt
    started, unix = time.perf_counter(), time.time()
    try:
        with phase(env, 'budget4_fresh_early', kind='root') as timing:
            os.environ['CELL_REASSIGN_PARENT_ID'] = timing['record_id']
            env['CELL_REASSIGN_PARENT_ID'] = timing['record_id']
            fresh_features = features.prepare(baseline, BASE / 'features', env)
            study = entry.TargetStudy(BASE, config, fresh_features, OUT / 'resource_manager')
            report = study.run_design(DESIGN)
            if report['status'] != 'early_complete':
                raise ValueError('Search did not terminate at portfolio freeze')
        terminals, evidence = read_terminal_slots(OUT, DESIGN)
        calls = route_calls(env)
        if calls['detailed_route'] != 0 or calls['step_dr'] != 0:
            raise ValueError('A native router was entered before the final portfolio was frozen')
        write(OUT / 'early_terminal_audit.json', evidence)
        write(OUT / 'run_result.json', dict(exit_code=0, wall_s=time.perf_counter() - started,
              started_unix=unix, finished_unix=time.time(), detailed_route_calls=0,
              terminal_slots=len(terminals), native_threads=int(env['NUM_CORES'])))
        return fresh_features
    except BaseException:
        write(OUT / 'run_result.json', dict(exit_code=1, wall_s=time.perf_counter() - started,
              started_unix=unix, finished_unix=time.time(), detailed_route_calls=0))
        raise
    finally:
        native.TargetRunner.run_command = original
        os.environ['CELL_REASSIGN_PARENT_ID'] = ''
        env['CELL_REASSIGN_PARENT_ID'] = ''


def evaluate_finals(frozen_rows, config, baseline, histories, workers, state, env):
    from adapter.native import read_inventory
    from adapter.route_audit import route_calls
    from general_reassign.selection import select_portfolio
    global DATA
    DATA = read_inventory(FEATURES['inventory'])
    DATA['interconnect_model'] = 'taiwei_signal_nets'
    DATA['master_compatibility'] = read(FEATURES['compatibility'])
    records, tasks, plans = {}, [], []
    for policy, frozen in frozen_rows:
        cid = frozen['candidate_id']
        qualified, binding = policy + ':' + cid, binding_for(policy, frozen)
        path = receipt_path(policy, cid)
        candidate = BASE / DESIGN / 'policies' / policy / 'candidates' / cid
        dispatch = OUT / 'route_dispatch' / (policy + '__' + cid + '.json')
        if path.exists():
            if qualified in state.get('receipt_sha256', {}) and sha(path) != state['receipt_sha256'][qualified]:
                raise ValueError('Completed route receipt changed: ' + qualified)
            record = read(path)
            validate_receipt(record, qualified, binding)
            records[qualified] = record
            state.setdefault('receipt_sha256', {})[qualified] = sha(path)
            plans.append(dict(candidate_id=qualified, action='existing_terminal_receipt'))
            continue
        terminal = candidate / 'final/final_result.json'
        if terminal.exists():
            if not dispatch.exists() or read(dispatch)['binding'] != binding:
                raise ValueError('Unbound final result cannot be recovered: ' + qualified)
            records[qualified] = finish_fresh(policy, frozen, read(terminal), recovered=True)
            state.setdefault('receipt_sha256', {})[qualified] = sha(path)
            plans.append(dict(candidate_id=qualified, action='recover_terminal_final_without_routing'))
            continue
        refuse_unfinished_dispatch(dispatch, candidate)
        reused, rejections = None, []
        for history in histories:
            reused, reason = try_saved_route(history, DESIGN, policy, frozen, FEATURES,
                                            read(candidate.parents[1] / 'config.json'))
            if reused is not None:
                break
            rejections.append(reason)
        if reused is not None:
            reused['binding'] = binding
            validate_receipt(reused, qualified, binding)
            write(path, reused)
            records[qualified] = reused
            state.setdefault('receipt_sha256', {})[qualified] = sha(path)
            plans.append(dict(candidate_id=qualified, action='reuse_saved_drt'))
        else:
            tasks.append((policy, frozen))
            plans.append(dict(candidate_id=qualified, action='new_drt', reuse_rejections=rejections))
    write(OUT / 'route_plan.json', dict(portfolio_frozen=True, plans=plans,
          fresh_drt_candidates=len(tasks), parallel_workers=min(workers, len(tasks)),
          native_threads=int(env['NUM_CORES'])))
    write(OUT / 'state.json', state)
    # Persist intent before starting each worker. An ambiguous interruption is
    # never permission to launch that candidate a second time.
    if tasks:
        with ProcessPoolExecutor(max_workers=min(workers, len(tasks)),
                                 mp_context=multiprocessing.get_context('fork')) as pool:
            futures = []
            for policy, frozen in tasks:
                write(OUT / 'route_dispatch' / (policy + '__' + frozen['candidate_id'] + '.json'),
                      dict(binding=binding_for(policy, frozen), dispatched_unix=time.time()))
                futures.append((policy, frozen, pool.submit(fresh_route, (policy, frozen))))
            for policy, frozen, future in futures:
                record = future.result()
                qualified = record['qualified_candidate_id']
                records[qualified] = record
                state.setdefault('receipt_sha256', {})[qualified] = sha(receipt_path(policy, frozen['candidate_id']))
                write(OUT / 'state.json', state)
    ordered = [records[policy + ':' + f['candidate_id']] for policy, f in frozen_rows]
    actual = route_calls(env)
    charged = sum(r['new_drt_calls'] for r in ordered)
    if actual['step_dr'] != 0 or actual['detailed_route'] != charged:
        raise ValueError('Observed invocation routing differs from the terminal receipt ledger')
    selection = select_portfolio(read(baseline / 'B_final/metrics.json'), [r['result'] for r in ordered],
                                 n=8, target_percent=float(config['objective']['target_percent']))
    report = dict(design=DESIGN, algorithm_version=VERSION, baseline=read(baseline / 'B_final/metrics.json'),
                  allocation=read(BASE / DESIGN / 'allocation.json'),
                  portfolio=read(BASE / DESIGN / 'portfolio.json'), selection=selection,
                  evaluation_records=[{k: v for k, v in r.items() if k != 'result'} for r in ordered],
                  fresh_drt_candidates=sum(r['evaluation_kind'] == 'new_drt' for r in ordered),
                  reused_drt_candidates=sum(r['evaluation_kind'] == 'reused_saved_drt' for r in ordered),
                  new_drt_calls=charged, final_feedback_to_search=False,
                  uninterrupted_routing_wall_available=not state.get('resumed', False),
                  route_runtime_definition='This invocation, including any exact saved DRT reuse; resumed runs are not uninterrupted wall measurements.')
    write(BASE / DESIGN / 'final_report.json', report)
    write(OUT / 'final_route_call_audit.json', dict(passed=True, actual=actual, charged_new_drt_calls=charged,
          reused_drt_candidates=report['reused_drt_candidates']))
    best = selection['best_eligible_candidate_id']
    if best is None:
        artifacts = read(baseline / 'B_final/validation.json')['artifacts']
    else:
        artifacts = records[best]['result']['routed_artifacts']
    return artifacts, dict(algorithm_version=VERSION, algorithm_status='complete',
        source=best or 'fixed_B', status='selected' if best else 'fallback',
        reason=selection['fallback_reason'], final_feedback_to_search=False,
        winner_rerouted=False, invocation_identity_sha256=INVOCATION,
        fresh_drt_calls=charged, reused_drt_candidates=report['reused_drt_candidates'])


def main():
    global OUT, BASE, DESIGN, FEATURES, INVOCATION
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-run', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--config', type=Path, help='Default: packaged effective configuration for this design')
    parser.add_argument('--route-workers', type=int, choices=(1, 2), default=1)
    parser.add_argument('--reuse-run', type=Path, action='append', default=[], help='Explicit opt-in; repeat for additional saved runs')
    parser.add_argument('--resume', action='store_true', help='Continue bound completed phases; never repeat an ambiguous DRT')
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 9):
        parser.error('Use CPython 3.9 with the rebuilt native helper')
    baseline = args.baseline_run.resolve(strict=True)
    OUT = args.out.resolve()
    BASE = OUT / 'run'
    DESIGN = read(baseline / 'B_postcts/identity.json')['design']
    if DESIGN not in read(PACKAGE / 'designs.json')['designs']:
        parser.error('Baseline design is outside the published 38-design dataset')
    validation = read(baseline / 'B_final/validation.json')
    if validation.get('passed') is not True:
        parser.error('An invalid baseline cannot be used for fallback')
    config_path = args.config or PACKAGE / 'configs' / (DESIGN + '.json')
    config = effective_config(read(config_path), DESIGN)
    histories = [saved_root(path) for path in args.reuse_run]
    if len(set(histories)) != len(histories):
        parser.error('Duplicate saved run')
    if OUT.exists() != args.resume:
        parser.error('Use a new output directory, or explicitly --resume an existing invocation')
    ensure_bound()
    entry = load_engine()
    from adapter.features import input_identity
    from general_reassign.resources import ResourceManager
    from early_terminal_slots import read_terminal_slots
    ResourceManager.reserve = immediate_reservation
    env = configure_environment(baseline)
    inputs = input_identity(baseline, env)
    identity = invocation_identity(config, baseline, inputs, args.route_workers, histories)
    INVOCATION = digest(identity)
    if not args.resume:
        OUT.mkdir(parents=True, exist_ok=False)
    with (OUT / '.controller.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('This invocation still has a live controller or worker')
        if args.resume:
            state = read(OUT / 'state.json')
            if read(OUT / 'invocation_identity.json') != identity or state['invocation_identity_sha256'] != INVOCATION:
                raise ValueError('Resume baseline, config, source, tool, threads or saved-run identity changed')
            state['resumed'] = True
            if state['status'] == 'complete':
                if state.get('commit_sha256') != sha(OUT / 'commit.json'):
                    raise ValueError('Completed commit receipt changed')
                for record in read(OUT / 'commit.json')['artifacts'].values():
                    verify_file(record)
                print('Already complete: ' + str(OUT / 'commit.json'))
                return 0
        else:
            write(OUT / 'invocation_identity.json', identity)
            BASE.mkdir()
            write(BASE / 'config.json', config)
            state = dict(status='created', invocation_identity_sha256=INVOCATION, receipt_sha256={})
            write(OUT / 'state.json', state)
            write(OUT / 'execution_options.json', dict(variant=VERSION, designs=[DESIGN],
                  policy_workers=4, repair_candidate_workers=2, final_workers=args.route_workers,
                  native_threads=int(env['NUM_CORES']), early_slots=16, final_cap=8,
                  historical_search_response_reuse=False, feature_reuse=False,
                  within_invocation_grt_cache=True, saved_drt_reuse_opt_in=bool(histories),
                  memory_max_bytes=MEMORY_MAX, memory_swap_max_bytes=0))
        try:
            metrics = read(baseline / 'B_final/metrics.json')
            if metrics['setup_wns_ns'] == metrics['setup_tns_ns'] == 0:
                provenance = dict(algorithm_version=VERSION, algorithm_status='complete', source='fixed_B',
                    status='skipped_no_setup_violation', early_slots=0, new_drt_calls=0,
                    reason='Baseline setup WNS and TNS are both exactly zero; no search or final evaluation dispatched.',
                    invocation_identity_sha256=INVOCATION, final_feedback_to_search=False, winner_rerouted=False)
                artifacts = validation['artifacts']
            else:
                if args.resume:
                    # A fully closed search can survive loss of the parent's
                    # phase receipt; partial searches are never rerun in place.
                    read_terminal_slots(OUT, DESIGN)
                    FEATURES = read(BASE / 'features/features.json')
                    if FEATURES['cache_identity'] != inputs:
                        raise ValueError('Completed early features no longer bind these inputs')
                    from adapter.features import prepare
                    FEATURES = prepare(baseline, BASE / 'features', env)
                else:
                    state['status'] = 'search_running'
                    write(OUT / 'state.json', state)
                    FEATURES = run_early(entry, config, baseline, env)
                portfolio, frozen = checked_frozen(BASE, DESIGN)
                frozen_hash = sha(BASE / DESIGN / 'portfolio.json')
                if state.get('frozen_portfolio_sha256', frozen_hash) != frozen_hash:
                    raise ValueError('Frozen portfolio changed after final dispatch')
                candidate_hash = digest(frozen)
                if state.get('frozen_candidates_sha256', candidate_hash) != candidate_hash:
                    raise ValueError('Policy frozen inputs changed after final dispatch')
                state.update(status='final_running', frozen_portfolio_sha256=frozen_hash,
                             frozen_candidates_sha256=candidate_hash)
                write(OUT / 'state.json', state)
                artifacts, provenance = evaluate_finals(frozen, config, baseline, histories,
                                                       args.route_workers, state, env)
            verify_file(identity['baseline_metrics'])
            verify_file(identity['baseline_validation'])
            commit = commit_handoff(OUT, artifacts, provenance)
            state.update(status='complete', finished_unix=time.time(), commit_sha256=sha(OUT / 'commit.json'))
            write(OUT / 'state.json', state)
            print('Completed ' + DESIGN + ': ' + commit['source'] + ' -> ' + str(OUT / 'commit.json'))
            return 0
        except BaseException as exc:
            state.update(status='failed_or_interrupted', error=type(exc).__name__ + ': ' + str(exc))
            write(OUT / 'state.json', state)
            write(OUT / 'algorithm_failure.json', dict(error=state['error'], traceback=traceback.format_exc(),
                  no_replacement_attempts=True, baseline_valid=True))
            raise


if __name__ == '__main__':
    sys.exit(main())
