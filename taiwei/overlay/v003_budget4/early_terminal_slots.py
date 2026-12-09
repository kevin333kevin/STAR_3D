"""Read all sixteen terminal early slots without changing their raw ledger.

One missing candidate_complete event is not evidence of an unused budget slot.
Only an unambiguous, already terminal NativeRepair search result may supply that
event's logical view. This reader never writes events or computes new hashes.
"""
from collections import Counter
from pathlib import Path
import json
import math

POLICIES = ('grt_joint_partition', 'grt_paired_interaction',
            'grt_native_repair', 'grt_endpoint_coloring')
NATIVE_REPAIR = 'grt_native_repair'
TIME_TOLERANCE = 0.05


def require(condition, message):
    if not condition:
        raise RuntimeError('Early terminal slots: ' + message)


def read(path):
    path = Path(path)
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError('Early terminal slots: cannot read ' + str(path)) from exc
    require(isinstance(value, dict), 'expected JSON object: ' + str(path))
    return value


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_terminal_slots(out, design):
    """Return (canonical terminal records, read-only evidence) or fail closed."""
    out = Path(out).resolve()
    require(isinstance(design, str) and design and Path(design).name == design,
            'invalid design name')
    base = out / 'run' / design
    events_path = out / 'run/events.jsonl'
    try:
        raw = [json.loads(line) for line in events_path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError) as exc:
        raise RuntimeError('Early terminal slots: unreadable raw event ledger: ' + str(events_path)) from exc
    require(all(isinstance(row, dict) for row in raw), 'non-object raw event')
    starts = [row for row in raw if row.get('phase') == 'candidate_start']
    terminals = [row for row in raw if row.get('phase') == 'candidate_complete']
    expected = {(policy, attempt) for policy in POLICIES for attempt in range(1, 5)}

    def keyed(rows, phase):
        result = {}
        for row in rows:
            policy, attempt, cid = row.get('policy'), row.get('attempt'), row.get('candidate_id')
            require(row.get('design') == design and policy in POLICIES,
                    phase + ' outside this design/four-policy scope')
            require(isinstance(attempt, int) and not isinstance(attempt, bool) and 1 <= attempt <= 4,
                    phase + ' must identify attempt 1..4')
            require(isinstance(cid, str) and cid and Path(cid).name == cid,
                    phase + ' has invalid candidate ID')
            key = (policy, attempt)
            require(key not in result, 'duplicate ' + phase + ' for ' + str(key))
            require(finite(row.get('unix')), phase + ' has no finite recorded timestamp')
            result[key] = row
        return result

    start_by_slot = keyed(starts, 'candidate_start')
    terminal_by_slot = keyed(terminals, 'candidate_complete')
    require(len(starts) == 16 and set(start_by_slot) == expected,
            'exactly four unique starts per policy are required')
    require(set(terminal_by_slot) <= expected, 'terminal event outside the sixteen slots')
    portfolio_path = base / 'portfolio.json'
    portfolio = read(portfolio_path)
    candidates = portfolio.get('candidates')
    require(isinstance(candidates, list) and portfolio.get('all_policy_search_closed') is True and
            portfolio.get('n_selected') == len(candidates) <= 8,
            'portfolio is not closed within the final-eight budget')
    frozen = portfolio.get('frozen_unix')
    require(finite(frozen), 'portfolio has no recorded freeze time')
    require(len({row.get('canonical_solution_fingerprint') for row in candidates}) == len(candidates) and
            all(isinstance(row.get('canonical_solution_fingerprint'), str) and
                row['canonical_solution_fingerprint'] for row in candidates),
            'frozen portfolio has duplicate or missing canonical states')
    started_candidates = {(row['policy'], row['candidate_id']) for row in starts}
    require(all((row.get('policy'), row.get('candidate_id')) in started_candidates for row in candidates),
            'frozen final candidate has no unique early start')
    closures = {}
    for policy in POLICIES:
        path = base / 'policies' / policy / 'search_complete.json'
        closure = read(path)
        require(closure.get('allocated') == closure.get('attempts') == 4 and
                'terminal_error' in closure and closure['terminal_error'] is None,
                'policy did not close its four allocated attempts: ' + policy)
        closures[policy] = path

    sources = []
    all_source_paths = {str(events_path), str(portfolio_path), *(str(p) for p in closures.values())}
    for key in sorted(expected):
        policy, attempt = key
        start = start_by_slot[key]
        cid = start['candidate_id']
        result_path = base / 'policies' / policy / 'candidates' / cid / 'search_result.json'
        result = read(result_path)
        all_source_paths.add(str(result_path))
        require(result.get('candidate_id') == cid and result.get('design', design) == design,
                'search result belongs to another slot: ' + str(key))
        require(result.get('status') in ('complete', 'failed'),
                'search result is nonterminal: ' + str(key))
        terminal = terminal_by_slot.get(key)
        if terminal is not None:
            require(terminal['candidate_id'] == cid and terminal.get('status') == result['status'] and
                    terminal.get('metrics') == result.get('metrics') and
                    terminal.get('failure_reason') == result.get('failure_reason'),
                    'raw terminal conflicts with its same-slot search result: ' + str(key))
            require(start['unix'] <= terminal['unix'] <= frozen,
                    'raw terminal lies outside its start/freeze interval: ' + str(key))
            continue

        require(policy == NATIVE_REPAIR,
                'missing terminal is not a supported NativeRepair ledger slot: ' + str(key))
        require(out in result_path.resolve().parents,
                'derived search result resolves outside this invocation')
        dispatch_path = base / 'policies' / policy / 'search/native_repair_dispatch_state.json'
        dispatch = read(dispatch_path)
        bound, order = dispatch.get('bound_slots'), dispatch.get('slot_order')
        ids, descriptors = dispatch.get('dispatched_ids'), dispatch.get('descriptors')
        require(dispatch.get('fixed_attempts') == dispatch.get('dispatch_count') == 4 and
                isinstance(bound, list) and isinstance(order, list) and len(bound) == len(order) == 4 and
                isinstance(ids, list) and len(ids) == len(set(ids)) == 4 and
                isinstance(descriptors, dict) and set(descriptors) == set(ids),
                'NativeRepair dispatch ledger is not an exact four-slot budget')
        require({row.get('slot_index') for row in bound} == {0, 1, 2, 3} and
                {row.get('slot_index') for row in order} == {0, 1, 2, 3} and
                len({row.get('candidate_id') for row in bound}) == 4,
                'NativeRepair slot/candidate binding is not one to one')
        for n in range(4):
            ledger_slot = next(row for row in bound if row['slot_index'] == n)
            declared_slot = next(row for row in order if row['slot_index'] == n)
            require(ledger_slot['candidate_id'] == ids[n] == start_by_slot[(policy, n + 1)]['candidate_id'] and
                    all(ledger_slot.get(k) == declared_slot.get(k)
                        for k in ('phase', 'phase_index', 'trajectory')),
                    'NativeRepair dispatch/start/attempt identity conflicts')
        slot = next(row for row in bound if row['slot_index'] == attempt - 1)
        descriptor = descriptors[cid]
        require(isinstance(descriptor, dict) and result.get('descriptor') == descriptor and
                descriptor.get('candidate_id') == cid,
                'same-slot result descriptor differs from the dispatch ledger')
        evidence = descriptor.get('native_repair_evidence') or {}
        require(all(evidence.get(k) == slot.get(k)
                    for k in ('slot_index', 'phase', 'phase_index', 'trajectory', 'action')),
                'NativeRepair descriptor does not bind this unique slot')
        source_mtime = result_path.stat().st_mtime
        close_mtime = closures[policy].stat().st_mtime
        require(start['unix'] - TIME_TOLERANCE <= source_mtime <= close_mtime and
                close_mtime <= frozen and dispatch_path.stat().st_mtime <= close_mtime,
                'derived terminal/dispatch/closure did not exist before the portfolio freeze')
        artifacts = []
        if slot.get('host_failure') is True:
            host = descriptor.get('host_failure') or {}
            require(result['status'] == 'failed' and result.get('host_failure_consumed_attempt') is True and
                    result.get('native_attempted') is False and result.get('physical_passed') is False and
                    result.get('timing_passed') is False and result.get('metrics') is None and
                    host.get('consumes_attempt') is True and isinstance(result.get('failure_reason'), str) and
                    result['failure_reason'] and result['failure_reason'] == host.get('reason'),
                    'missing host-failure event lacks a charged, terminal same-slot failure')
            derivation_kind = 'charged_host_failure_search_result'
        else:
            metrics = result.get('metrics')
            require(slot.get('host_failure') is False and result['status'] == 'complete' and
                    result.get('physical_passed') is True and result.get('timing_passed') is True and
                    result.get('failure_terminal') is False and isinstance(metrics, dict) and
                    all(finite(metrics.get(k)) for k in
                        ('setup_wns_ns', 'setup_tns_ns', 'power_total_w', 'design_area_um2')) and
                    result.get('native_calls', {}).get('detailed_route') == 0,
                    'missing native event lacks complete physical/timing/metric evidence')
            for name in ('grt_odb', 'grt_sdc', 'grt_inventory'):
                artifact = result.get(name)
                require(isinstance(artifact, dict) and isinstance(artifact.get('path'), str),
                        'missing necessary GRT artifact record: ' + name)
                path = Path(artifact['path']).resolve()
                require(out in path.parents and path.is_file() and
                        isinstance(artifact.get('bytes'), int) and not isinstance(artifact['bytes'], bool) and
                        artifact['bytes'] > 0 and path.stat().st_size == artifact['bytes'] and
                        path.stat().st_mtime <= frozen,
                        'GRT artifact is absent, changed in size, foreign, or post-freeze: ' + name)
                artifacts.append(dict(name=name, path=str(path), bytes=path.stat().st_size,
                                      mtime_unix=path.stat().st_mtime))
            derivation_kind = 'completed_native_search_result'
        source = dict(policy=policy, attempt=attempt, candidate_id=cid, slot_index=attempt-1,
            status=result['status'], derivation_kind=derivation_kind, search_result=str(result_path),
            dispatch_state=str(dispatch_path), search_complete=str(closures[policy]),
            portfolio=str(portfolio_path), source_mtime_unix=source_mtime,
            policy_closed_mtime_unix=close_mtime, portfolio_frozen_unix=frozen,
            artifacts=artifacts, verification='Existing JSON/ledger equality and file stat only; no new hash.')
        terminal_by_slot[key] = dict(phase='candidate_complete', design=design, policy=policy,
            attempt=attempt, candidate_id=cid, status=result['status'], metrics=result.get('metrics'),
            failure_reason=result.get('failure_reason'), unix=source_mtime,
            derived=True, terminal_slot_provenance=source)
        sources.append(source)
        all_source_paths.add(str(dispatch_path))
        all_source_paths.update(artifact['path'] for artifact in artifacts)

    require(set(terminal_by_slot) == expected, 'all sixteen terminal slots are still required')
    records = [terminal_by_slot[(policy, n)] for policy in POLICIES for n in range(1, 5)]
    counts = dict(Counter(row['policy'] for row in records))
    proof = dict(schema='early_terminal_slots_v1', passed=True, design=design,
        events_path=str(events_path), raw_start_count=len(starts), raw_terminal_count=len(terminals),
        logical_terminal_count=len(records), slots_by_policy=counts,
        missing_event_sources=sources, reconstructed_slots=sources,
        raw_terminal_events_preserved=True, events_modified=False,
        source_paths=sorted(all_source_paths))
    return records, proof
