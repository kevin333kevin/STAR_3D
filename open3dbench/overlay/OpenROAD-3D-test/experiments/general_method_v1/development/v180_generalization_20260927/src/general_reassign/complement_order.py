"""S1: at most two existing-union scheduling overrides per invocation.

No proposal generation, descriptor mutation, admission change or native calls.
Observations are already parsed current-parent placement data, supplied by the
caller. Keep state/decision records separate from descriptor identity.
"""
from .search_policy import next_descriptor

MAX_PRIORITY_OPPORTUNITIES = 2
MAX_PREFIX_CELLS = 4


def _is_union(desc):
    # Match v127 mechanism precedence, including bulk's shared evidence fields.
    return (desc.get('family') != 'geometry_reduced_bundle'
            and not desc.get('bulk_evidence')
            and bool(desc.get('path_evidence', {}).get('current_seed_candidate_id')))


def current_tns_leader(records, baseline):
    good = [r for r in records
            if r.get('status') == 'complete' and r.get('physical_passed')
            and r.get('timing_passed')
            and r.get('metrics', {}).get('setup_tns_ns', float('-inf')) > baseline['setup_tns_ns']]
    return min(good, key=lambda r: (-r['metrics']['setup_tns_ns'], r['candidate_id'])) if good else None


def existing_prefix_hints(pending, records, baseline, observations, migration_targets):
    """Recognize existing maps only; migration_targets is the eligible B pair map.

    observations[parent_id] = {observation_candidate_id, endpoint_slacks,
                              paths, tier_by_instance}.
    endpoint_slacks is the complete current setup table. paths are actual max
    data paths with ordered ordinary cells (HBTs excluded by the existing parser).
    tier_by_instance comes from THAT parent's geometry inventory, not B.

    Prefix starts: an eligible-run entry or a current-path tier crossing's
    receiver. Lengths 1..4 cannot cross an ineligible ordinary cell. Incidence
    alone, a stale parent report, or an absent worst path yields no hint.
    """
    parent = current_tns_leader(records, baseline)
    if parent is None:
        return {}
    pid = parent['candidate_id']
    obs = observations.get(pid, {})
    slacks = obs.get('endpoint_slacks', {})
    if obs.get('observation_candidate_id') != pid or not slacks:
        return {}
    worst = min(slacks, key=lambda e: (slacks[e], e))
    if slacks[worst] >= 0:
        return {}
    seed = parent['descriptor']['targets']
    tiers = obs.get('tier_by_instance', {})
    # Index exact symbolic union maps; capacity donors are handled below.
    prefixes = {}
    for path in obs.get('paths', []):
        if path.get('mode') != 'max' or path.get('endpoint') != worst:
            continue
        cells = path['cells']
        for i, name in enumerate(cells):
            if name not in migration_targets or name not in tiers:
                continue
            if i and cells[i-1] in migration_targets:
                if cells[i-1] not in tiers or tiers[cells[i-1]] == tiers[name]:
                    continue
            for size in range(1, MAX_PREFIX_CELLS + 1):
                prefix = cells[i:i+size]
                if len(prefix) != size or any(n not in migration_targets for n in prefix):
                    break
                proposed = {**seed, **{n:migration_targets[n] for n in prefix}}
                if proposed == seed or any(proposed[n] != master for n, master in seed.items()):
                    continue
                key = tuple(sorted(proposed.items()))
                hint = {'parent_id':pid, 'worst_endpoint':worst,
                        'prefix_cells':list(prefix), 'prefix_start':i,
                        'partner_objective':'current_worst_path_prefix'}
                old = prefixes.get(key)
                if old is None or (len(prefix), i, prefix) < (len(old['prefix_cells']), old['prefix_start'], old['prefix_cells']):
                    prefixes[key] = hint
    hints = {}
    for desc in pending:
        if not _is_union(desc) or desc['path_evidence']['current_seed_candidate_id'] != pid:
            continue
        targets = desc['targets']
        if any(targets.get(n) != master for n, master in seed.items()):
            continue
        # Existing pool eligibility/capacity gates remain authoritative. Do not
        # reinterpret arbitrary extra target cells as a contiguous prefix.
        donors = set(desc.get('capacity_compensation', {}).get('donors', [])) - set(seed)
        primary = {n:m for n,m in targets.items() if n not in donors}
        hint = prefixes.get(tuple(sorted(primary.items())))
        if hint is not None:
            hints[desc['candidate_id']] = hint
    return hints


def next_with_complement(pending, records, baseline, observations, migration_targets,
                         state, *, remaining_native_attempts, enabled=True):
    """Drop-in selection wrapper; returns (original descriptor, sidecar event).

    Caller owns the unchanged v127 stopping/portfolio/admission/native budgets.
    Call only at the existing dispatch site, never from admit_feedback. Persist
    state with the invocation's search trace; reuse it across refresh/restart.
    Priority is limited to the S0-selected mechanism AND lane. Failed attempts
    still consume their selection opportunity; donor variants of the same
    prefix do not receive a second promotion.
    """
    if remaining_native_attempts <= 0 or not pending:
        return None, {'reason':'budget_exhausted' if remaining_native_attempts <= 0 else 'empty_pool',
                      'priority_applied':False}
    nominal = next_descriptor(list(pending), records, baseline)
    chosen = nominal
    hints = existing_prefix_hints(pending, records, baseline, observations, migration_targets) if enabled else {}
    used = int(state.get('priority_used', 0))
    seen = {(x['parent_id'], tuple(x['prefix_cells'])) for x in state.get('served_prefixes', [])}

    def prefix_key(hint):
        return hint['parent_id'], tuple(hint['prefix_cells'])

    reason = 's0'
    if enabled and _is_union(nominal) and used < MAX_PRIORITY_OPPORTUNITIES:
        choices = [d for d in pending if d['candidate_id'] in hints
                   and d.get('lane', 'wns') == nominal.get('lane', 'wns')
                   and prefix_key(hints[d['candidate_id']]) not in seen]
        if choices:
            chosen = min(choices, key=lambda d: (len(hints[d['candidate_id']]['prefix_cells']),
                         hints[d['candidate_id']]['prefix_start'], d.get('capacity_variant', 0),
                         d['candidate_id']))
            reason = 'existing_prefix_priority' if chosen is not nominal else 'already_s0_prefix'
        else:
            reason = 'no_compatible_prefix_in_s0_lane'
    elif enabled and used >= MAX_PRIORITY_OPPORTUNITIES:
        reason = 'priority_budget_exhausted'
    applied = chosen is not nominal
    if applied:
        state['priority_used'] = used + 1
    hint = hints.get(chosen['candidate_id'])
    if enabled and hint is not None and prefix_key(hint) not in seen:
        state.setdefault('served_prefixes', []).append({
            'parent_id':hint['parent_id'], 'prefix_cells':list(hint['prefix_cells'])})
    pending.remove(chosen)
    return chosen, {'reason':reason, 'priority_applied':applied,
                    'priority_used':state.get('priority_used', 0),
                    's0_candidate_id':nominal['candidate_id'],
                    'selected_candidate_id':chosen['candidate_id'], 'hint':hint}
