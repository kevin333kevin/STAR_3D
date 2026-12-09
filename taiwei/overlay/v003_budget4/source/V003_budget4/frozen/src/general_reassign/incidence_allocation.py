"""Current-B structural coverage for one bounded exploration opportunity.

No descriptors are generated; no timing prediction, model call or hard gate.
"""
from collections import defaultdict


def build_incidence(data, groups, paths, endpoint_slacks):
    negative = sorted(e for e, s in endpoint_slacks.items() if s < 0)
    bits = {e: 1 << i for i, e in enumerate(negative)}
    pin_group, cell_groups = {}, defaultdict(set)
    for g in groups:
        for net in g['nets']:
            for p in data['nets'][net]['pins']:
                key = p['name'] + '/' + p['pin'] if p['kind'] == 'I' else p['name']
                pin_group[key] = g['key']
        for p in g['endpoints']:
            if p['kind'] == 'I':
                cell_groups[p['name']].add(g['key'])
    component_masks, direct_masks = defaultdict(int), defaultdict(int)
    missing = set()
    for path in paths:
        bit = bits.get(path['endpoint'], 0)
        if path.get('mode') != 'max' or not bit:
            continue
        for point in path['points']:
            pin = point['pin']
            if pin in pin_group:
                component_masks[pin_group[pin]] |= bit
            else:
                missing.add(pin)
            if '/' in pin:
                direct_masks[pin.rsplit('/', 1)[0]] |= bit
    return {'endpoints': negative, 'debts': [-endpoint_slacks[e] for e in negative],
            'cell_components': cell_groups, 'component_masks': component_masks,
            'direct_masks': direct_masks, 'missing_reported_pins': sorted(missing)}


def mask_debt(mask, debts):
    value = 0.
    while mask:
        bit = mask & -mask
        value += debts[bit.bit_length() - 1]
        mask ^= bit
    return value


def target_mask(index, targets):
    mask = 0
    for n in targets:
        for component in index['cell_components'].get(n, ()):
            mask |= index['component_masks'].get(component, 0)
    return mask


def covered_before(records, masks):
    """Count endpoint coverage from completed fresh-STA candidate maps.

    It does NOT imply observed timing changed, is supported by the local model,
    or that this endpoint is solved. Geometry failures do not enter this mask.
    """
    mask = 0
    for r in records:
        if r.get('status') == 'complete' and r.get('timing_passed'):
            mask |= masks[r['candidate_id']]
    return mask


def choose_incidence_opportunity(nominal, alternatives, masks, debts, covered, *, used=False,
                                protected_priority=False, remaining_native_attempts=1):
    """Caller supplies ORIGINAL S0 order in the SAME mechanism/lane/history tier.

    At most one opportunity per invocation. Initial paired reservations and S1
    hints bypass it. Exact coverage ties keep the nominal. Unknown electrical
    keys are not consulted or rejected. Selection is BEFORE model-window setup,
    so a model-unknown nominal can still receive its ordinary native attempt.
    """
    if used or protected_priority or remaining_native_attempts <= 0:
        return nominal, {'override': False, 'reason': 'existing_priority_or_budget'}
    choices = [nominal] + [d for d in alternatives if d['candidate_id'] != nominal['candidate_id']]
    scores = {d['candidate_id']: mask_debt(masks[d['candidate_id']] & ~covered, debts) for d in choices}
    # One repeated-footprint exploration opportunity, not a wholesale
    # replacement of S0 by maximum coverage (slot2's novel unknown survives).
    if scores[nominal['candidate_id']] > 0:
        return nominal, {'override': False, 'reason': 'nominal_has_new_component_incidence',
                         'nominal_uncovered_debt_ns': scores[nominal['candidate_id']], 'predicted_gain': None}
    chosen = max(choices, key=lambda d: scores[d['candidate_id']])
    changed = chosen['candidate_id'] != nominal['candidate_id'] and scores[chosen['candidate_id']] > scores[nominal['candidate_id']]
    return (chosen if changed else nominal), {'override': changed,
        'reason': 'new_B_component_endpoint_debt_exploration' if changed else 'nominal_already_max_coverage',
        'nominal_uncovered_debt_ns': scores[nominal['candidate_id']],
        'chosen_uncovered_debt_ns': scores[chosen['candidate_id']], 'predicted_gain': None}


def dispatch_incidence(nominal, pending, records, index, state, *, remaining_native_attempts):
    """One same-mechanism/lane untried-seed override; caller owns priority guards."""
    from .electrical.ranking import mechanism
    if index['missing_reported_pins']:
        return nominal, {'override': False, 'reason': 'incidence_unknown',
                         'missing_reported_pin_count': len(index['missing_reported_pins'])}
    seeds = {r['descriptor'].get('capacity_seed_id', r['candidate_id']) for r in records}
    if nominal.get('capacity_seed_id', nominal['candidate_id']) in seeds:
        return nominal, {'override': False, 'reason': 'preserve_measured_seed_priority'}
    attempt = len(records) + 1
    group = (mechanism(nominal), nominal.get('lane', 'wns'))
    alternatives = sorted((d for d in pending
        if (mechanism(d), d.get('lane', 'wns')) == group
        and d.get('capacity_seed_id', d['candidate_id']) not in seeds
        and d.get('paired_closure_evidence', {}).get('initial_attempt_slot', 0) <= attempt),
        key=lambda d: (-d.get('lane_score', 0), d['candidate_id']))
    descriptors = [nominal] + alternatives + [r['descriptor'] for r in records]
    masks = {d['candidate_id']: target_mask(index, d['targets']) for d in descriptors}
    covered = covered_before(records, masks)
    chosen, event = choose_incidence_opportunity(nominal, alternatives, masks,
        index['debts'], covered, used=bool(state.get('used')),
        remaining_native_attempts=remaining_native_attempts)
    event.update(attempt=attempt, nominal_candidate_id=nominal['candidate_id'],
        selected_candidate_id=chosen['candidate_id'], mechanism=group[0], lane=group[1],
        same_untried_seed_tier_alternatives=len(alternatives),
        missing_reported_pin_count=len(index['missing_reported_pins']),
        native_budget_changed=False, coverage_is_predicted_gain=False)
    if event['override']:
        donors = set(chosen.get('capacity_compensation', {}).get('donors', []))
        primary_mask = target_mask(index, set(chosen['targets']) - donors)
        whole_mask = masks[chosen['candidate_id']]
        event.update(primary_component_debt_ns=mask_debt(primary_mask, index['debts']),
            donor_only_component_debt_ns=mask_debt(whole_mask & ~primary_mask, index['debts']),
            model_window_skipped=True)
        pending.remove(chosen)
        pending.append(nominal)
        state.update(used=True, candidate_id=chosen['candidate_id'], attempt=attempt)
    return chosen, event
