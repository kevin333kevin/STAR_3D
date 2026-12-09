"""Order partial prefixes within the electrical window.

Shares one opportunity with direct-launch exploration.
"""
import math
from collections import Counter
from .ranking import select_window


def _tokens(p):
    stages = [s['stage'] for s in p['successful_prefix_stages']]
    boundary = p.get('first_unknown_boundary', {}).get('stage')
    if boundary:
        stages.append(boundary)
    arcs = [('arc', s['input'], s['output'], s['input_transition'], s['output_transition']) for s in stages]
    edges = [('net', e['component'], e['driver'], e['receiver']) for e in p['prefix_edges']]
    return tuple(arcs + edges)


def _observation(p):
    reasons = []
    q = p.get('prefix_quality', {})
    if q.get('metadata_complete') is not True:
        reasons.append('missing_prefix_quality_metadata')
    extrapolated = q.get('extrapolated') is True
    if not isinstance(q.get('extrapolated'),bool):
        reasons.append('prefix_extrapolation_metadata_unknown')
    if q.get('anchored_slew_clamps'):
        reasons.append('prefix_slew_clamped')
    ci = p.get('conditional_interval') or {}
    if ci.get('status') != 'complete_same_condition_envelope' or ci.get('errors'):
        reasons.append('conditional_interval_incomplete')
    branches = ci.get('per_condition', [])
    if not branches:
        reasons.append('missing_conditions')
    values = []
    prefix = p.get('signed_prefix_arrival_delta_ns')
    for branch in branches:
        extrapolated |= branch.get('extrapolated') is True
        if not isinstance(branch.get('extrapolated'),bool):
            reasons.append('conditional_extrapolation_metadata_unknown')
        if branch.get('anchored_slew_clamped') is not False:
            reasons.append('conditional_clamped_or_metadata_missing')
        delta = branch.get('delay_delta_ns')
        if branch.get('status') != 'estimated' or not isinstance(delta, (int,float)) or not math.isfinite(delta):
            reasons.append('conditional_branch_unknown')
        elif isinstance(prefix, (int,float)) and math.isfinite(prefix):
            values.append(prefix + delta)
        else:
            reasons.append('prefix_arrival_unknown')
    try:
        tokens = _tokens(p)
    except (KeyError,TypeError):
        tokens = ()
        reasons.append('physical_prefix_identity_unknown')
    if not tokens:
        reasons.append('empty_physical_prefix')
    return {'id':p.get('id'), 'endpoint':p.get('endpoint'), 'signature':tokens,
            'prefix_arrival_delta_ns':prefix, 'reasons':sorted(set(reasons)),
            'extrapolated':extrapolated,
            'upper_ns':max(values) if values and not reasons else None}


def prefix_features(raw):
    """Physical overlap groups, no endpoint-debt sum or full timing prediction.

    Worst branch/tag within each overlap group; best strictly negative group
    across groups is an exploratory local magnitude only. Any observed unknown
    or positive group disables this optional comparison, not the candidate.
    """
    observations = [_observation(p) for p in raw.get('partial_prefix_estimates', [])]
    parent = list(range(len(observations)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    token_owner = {}
    for i,o in enumerate(observations):
        for token in o['signature']:
            if token in token_owner:
                parent[find(i)] = find(token_owner[token])
            else:
                token_owner[token] = i
    groups = {}
    for i,o in enumerate(observations):
        groups.setdefault(find(i), []).append(o)
    clusters = []
    for members in groups.values():
        reasons = sorted({r for m in members for r in m['reasons']})
        upper = max(m['upper_ns'] for m in members) if not reasons else None
        clusters.append({'tags':sorted({m['id'] for m in members if m['id'] is not None}),
            'endpoints':sorted({m['endpoint'] for m in members if m['endpoint'] is not None}),
            'unique_prefixes':len({m['signature'] for m in members}),
            'physical_signatures':list(dict.fromkeys(m['signature'] for m in members)),
            'upper_ns':upper, 'reasons':reasons,
            'extrapolated':any(m['extrapolated'] for m in members)})
    usable = (bool(clusters) and all(c['upper_ns'] is not None and c['upper_ns']<=0 for c in clusters)
              and any(c['upper_ns']<0 for c in clusters))
    quality_tier = int(any(c['extrapolated'] for c in clusters)) if usable else None
    return {'status':'directional_partial' if usable else 'descriptive_only',
            'quality_tier':quality_tier,
            'quality_label':('extrapolated_exploration' if quality_tier else 'no_recorded_extrapolation') if usable else 'unranked',
            'exploration_magnitude_ns':max(-c['upper_ns'] for c in clusters) if usable else None,
            'clusters':clusters, 'tag_count':len(observations),
            'physical_cluster_count':len(clusters), 'endpoint_debt_summed':False,
            'same_condition_assumption':True, 'downstream_unknown':True,
            'global_TNS_prediction':None, 'full_support_promoted':False}


def select_window_with_prefix(nominal, pending, score, *, window_size, records=(), baseline=None,
                              shared_state, remaining_native_attempts, s1_hint=False,
                              paired_reserved=False):
    """Wrapper around frozen v138 window; only synthesize cached observations.

    Caller runs existing direct-launch first and returns on its override. Pass
    its SAME persisted state here. Candidate eligibility/capacity/pool and total
    native/model budgets remain owned by the existing caller/scorer.
    """
    if s1_hint or remaining_native_attempts<=0:
        return nominal, {'prefix_override':False,'reason':'S1_or_no_native_budget'}
    observations = {}
    def capture(d):
        row = score(d)  # one call at exactly the original select_window position
        observations[d['candidate_id']] = row
        return row
    chosen,event = select_window(nominal,pending,capture,window_size=window_size,
                                records=records,baseline=baseline)
    event.update(prefix_override=False,partial_opportunity_shared_with_direct_launch=True)
    if shared_state.get('used') or paired_reserved or nominal.get('paired_closure_evidence',{}).get('initial_attempt_slot') is not None:
        event['prefix_reason']='shared_opportunity_used_or_paired_protected'
        return chosen,event
    if any(r.get('local_priority_key_ascending') is not None for r in observations.values()):
        event['prefix_reason']='preserve_full_key_or_mixed_support_window'
        return chosen,event
    tried = Counter(r['descriptor'].get('capacity_seed_id',r['candidate_id']) for r in records)
    if tried[nominal.get('capacity_seed_id',nominal['candidate_id'])]:
        event['prefix_reason']='preserve_tried_seed_layer'
        return chosen,event
    by_id = {d['candidate_id']:d for d in [nominal,*pending]}
    magnitudes, partial_keys = {}, {}
    attempted_maps = {tuple(sorted(r['descriptor']['targets'].items())) for r in records}
    for cid in event['window_candidate_ids']:
        desc = by_id[cid]
        row = observations[cid]
        partial = row.get('partial_prefix_features',{})
        value = partial.get('exploration_magnitude_ns')
        if (row.get('status') == 'modeled' and partial.get('status') == 'directional_partial'
                and isinstance(value,(int,float)) and math.isfinite(value) and value>0
                and partial.get('quality_tier') in (0,1)
                and not tried[desc.get('capacity_seed_id',cid)]
                and desc.get('paired_closure_evidence',{}).get('initial_attempt_slot') is None
                and tuple(sorted(desc['targets'].items())) not in attempted_maps):
            magnitudes[cid]=value
            partial_keys[cid]=(partial['quality_tier'],-value)
    event['partial_local_magnitudes_ns']=magnitudes
    event['partial_quality_keys']=partial_keys
    if not magnitudes:
        event['prefix_reason']='no_usable_existing_window_partial'
        return chosen,event
    # Insertion order follows nominal first, then actual S0 window order.
    winner = min(partial_keys,key=partial_keys.get)
    if winner == nominal['candidate_id']:
        event['prefix_reason']='nominal_kept_on_best_or_exact_tie'
        return nominal,event
    selected = by_id[winner]
    if tuple(sorted(selected['targets'].items())) == tuple(sorted(nominal['targets'].items())):
        event['prefix_reason']='same_complete_map'
        return nominal,event
    pending.remove(selected)
    pending.append(nominal)
    shared_state.update(used=True,source='partial_prefix_window',candidate_id=winner,attempt=len(records)+1)
    event.update(prefix_override=True,priority_applied=True,selected_candidate_id=winner,
                 prefix_reason='single_shared_opportunity_existing_all_unknown_window')
    return selected,event
