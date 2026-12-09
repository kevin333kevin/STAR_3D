"""Observed-support local heuristic features, never a full TNS estimator."""
from collections import defaultdict
from .affected_support import affected_support
from .partial_launch import partial_launch_features


def local_rank_features(model, result, complete_B_endpoint_slacks):
    by_endpoint = defaultdict(list)
    seen = set()
    for t in result['supported_traces']:
        # Distinct path tags survive. Duplicated serialized tags do not add debt.
        key = (t['endpoint'], t['id'])
        if key not in seen:
            seen.add(key)
            by_endpoint[t['endpoint']].append(t)
    negative = {e: -s for e, s in complete_B_endpoint_slacks.items() if s < 0}
    rows = []
    for e, traces in sorted(by_endpoint.items()):
        if e not in negative:
            continue
        b = min(t['B_slack_ns'] for t in traces)
        m = min(t['B_slack_ns']-t['delta_arrival_ns'] for t in traces)
        rows.append({'endpoint': e, 'supported_tags': len(traces), 'B_debt_ns': negative[e],
                     'B_sampled_slack_ns': b, 'M_local_sampled_slack_ns': m,
                     'local_worst_tag_slack_delta_ns': m-b})
    debt = sum(r['B_debt_ns'] for r in rows)
    total_debt = sum(negative.values())
    weighted = sum(r['B_debt_ns']*r['local_worst_tag_slack_delta_ns'] for r in rows)/debt if debt else None
    worst_delta = (min(r['M_local_sampled_slack_ns'] for r in rows)
                   -min(r['B_sampled_slack_ns'] for r in rows)) if rows else None
    scope = set(model.get('all_affected_components', model['affected_components']))
    scope.update(x['component'] for x in result['affected_loads'])
    unknown_pairs, unknown_components = set(), set()
    for x in result['unknown_side_nets']:
        unknown_components.add(x['component'])
        unknown_pairs.update((x['component'], p) for p in x.get('receivers', []))
    scope.update(unknown_components)
    receiver_total = sum(len(model['components'][c]['receivers']) for c in scope if c in model['components'])
    missing_components = scope-set(model['components'])
    unknown_fraction = len(unknown_pairs)/receiver_total if receiver_total and not missing_components else None
    unsupported_e = {x['endpoint'] for x in result['unsupported_traces'] if x.get('endpoint') in negative}
    values = {'supported_endpoints': len(rows), 'supported_B_debt_ns': debt,
        'complete_B_negative_debt_ns': total_debt, 'supported_debt_fraction': debt/total_debt if total_debt else None,
        'unsupported_tag_endpoint_debt_ns': sum(negative[e] for e in unsupported_e),
        'unrepresented_endpoint_debt_ns': sum(v for e, v in negative.items() if e not in by_endpoint),
        'debt_weighted_local_slack_delta_ns': weighted,
        'sampled_worst_slack_delta_ns': worst_delta,
        'unknown_components': len(unknown_components), 'electrical_scope_components': len(scope),
        'unknown_receiver_incidences': len(unknown_pairs), 'scope_receiver_incidences': receiver_total,
        'unknown_receiver_fraction': unknown_fraction,
        'missing_component_count': len(missing_components),
        'extrapolated_trace_fraction': sum(t['extrapolated'] for t in result['supported_traces'])/len(result['supported_traces']) if result['supported_traces'] else None,
        'endpoint_features': rows, 'global_TNS_prediction': None}
    # Example common within-slot ordering, not an eligibility gate. Unsupported
    # proposals retain their existing unscored/exploration dispatch route.
    values['local_priority_key_ascending'] = (
        [0, int(worst_delta < 0), -weighted,
         unknown_fraction if unknown_fraction is not None else 1.,
         -values['supported_debt_fraction']] if weighted is not None else None)
    support=affected_support(model['trace_incidence_manifest'],result,complete_B_endpoint_slacks,
                             values['local_priority_key_ascending'])
    values['affected_trace_support']=support
    values['local_priority_key_ascending']=support['local_priority_key_ascending']
    values['partial_launch_features']=partial_launch_features(result.get('partial_launch_estimates',[]))
    return values
