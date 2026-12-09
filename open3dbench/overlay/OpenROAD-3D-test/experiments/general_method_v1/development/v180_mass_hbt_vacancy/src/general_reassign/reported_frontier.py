"""Bounded per-endpoint observation frontiers; coverage is not delay gain.

The caller supplies paths and complete endpoint rows from one current-invocation
observation. Structural frontiers remain an explicit fallback, not measured
path incidence. Conditional electrical-model support is deliberately irrelevant
to whether a native STA path was observed.
"""
from collections import Counter, defaultdict, deque
import math


def data_bounds(path, cells, masters, control_terminals):
    """Return data interval and a verified launch-side start, using native pins.

    Capture-clock expansions have already been excluded by read_native_paths.
    Launch-clock points before sequential Q are excluded here, without matching
    any clock/Q/master name. Missing launch evidence disables only that side.
    """
    seq = path['cells']
    endpoint = path['endpoint']
    if endpoint in control_terminals:
        return None, 'control_endpoint'
    lo, hi = 0, len(seq) - 1
    terminal = endpoint.rsplit('/', 1)[0] if '/' in endpoint else None
    if hi >= 0 and seq[hi] == terminal and cells.get(seq[hi], {}).get('sequential'):
        hi -= 1
    arcs = path.get('arcs', ())
    for arc in arcs:
        name = arc.get('instance')
        if name not in cells or not cells[name].get('sequential'):
            continue
        pin = arc.get('pin_name', '').rsplit('/', 1)[-1]
        master = arc.get('master', cells[name].get('master'))
        io = masters.get(master, {}).get('pins', {}).get(pin, {}).get('io')
        if io == 'OUTPUT' and name in seq:
            lo = seq.index(name) + 1
            return (lo, hi, True), 'sequential_native_output'
    if arcs and arcs[0].get('instance') is None and arcs[0].get('master') == 'in':
        return (lo, hi, True), 'native_input_port'
    return (lo, hi, False), 'launch_pin_evidence_missing_endpoint_only'


def observed_frontiers(endpoint_rows, structural_frontiers, paths, cells, *,
                       eligible, protected=(), max_frontier_cells=64,
                       max_depth=12, max_visited_nodes=512,
                       observation_id, path_observation_id, endpoint_observation_id,
                       masters=None, control_terminals=()):
    if (not observation_id or observation_id != path_observation_id
            or observation_id != endpoint_observation_id):
        raise ValueError('paths and full endpoint rows must bind to the same observation')
    if min(max_frontier_cells, max_depth, max_visited_nodes) <= 0:
        raise ValueError('frontier traversal limits must be positive')
    eligible, protected = set(eligible), set(protected)
    masters = masters or {}
    control_terminals = set(control_terminals)
    negatives = {}
    for row in endpoint_rows:
        slack = float(row.get('slack', row.get('slack_ns', math.inf)))
        if (row.get('mode', 'max') not in ('max', 'setup')
                or not row.get('constrained', True) or not math.isfinite(slack) or slack >= 0):
            continue
        ep = row['endpoint']
        negatives[ep] = min(negatives.get(ep, 0.0), slack)
    grouped, discarded = defaultdict(list), Counter()
    for path in paths:
        ep = path.get('endpoint')
        if path.get('mode') not in ('max', 'setup'):
            discarded['not_setup_data_path'] += 1
            continue
        if ep not in negatives:
            discarded['not_current_negative_endpoint'] += 1
            continue
        slack = path.get('slack_ns')
        if slack is None or not math.isfinite(float(slack)) or float(slack) >= 0:
            discarded['not_reported_negative_path'] += 1
            continue
        # A native parser may explicitly mark a missing/invalid cell sequence.
        # This is distinct from downstream NLDM conditional ambiguity.
        if path.get('incidence_supported', True) is False or not path.get('cells'):
            discarded['missing_path_incidence'] += 1
            continue
        grouped[ep].append(path)

    result, rows = {}, []
    for ep in sorted(negatives):
        queue = deque()
        boundary_reasons = Counter()
        # One endpoint-side and one launch-side step per path per round.
        # Each side keeps the original inclusive depth<=12, not a deeper BFS.
        for ordinal, path in enumerate(grouped.get(ep, ())[:max_visited_nodes]):
            bounds, reason = data_bounds(path, cells, masters, control_terminals)
            boundary_reasons[reason] += 1
            if bounds is None:
                continue
            lo, hi, launch_known = bounds
            if lo > hi:
                continue
            seq = path['cells']
            queue.append((ordinal, seq, hi, 0, -1, lo, hi, 'endpoint'))
            if launch_known:
                queue.append((ordinal, seq, lo, 0, 1, lo, hi, 'launch'))
        visited, ordered, used = 0, [], set()
        seen_positions, side_members = set(), {'launch':set(), 'endpoint':set()}
        stopped = Counter()
        while queue and visited < max_visited_nodes and len(ordered) < max_frontier_cells:
            ordinal, seq, pos, depth, direction, lo, hi, side = queue.popleft()
            if pos < lo or pos > hi:
                continue
            if depth > max_depth:
                stopped['depth_limit'] += 1
                continue
            if (ordinal, pos) in seen_positions:
                continue  # Two short segments met; no duplicate visit/debt.
            seen_positions.add((ordinal, pos))
            name = seq[pos]
            visited += 1
            cell = cells.get(name)
            if cell is None:
                stopped['missing_inventory_cell'] += 1
                continue
            barrier = (name in protected or cell.get('protected') or cell.get('sequential')
                       or cell.get('block') or cell.get('dont_touch') or cell.get('fixed')
                       or cell.get('kind') in ('macro', 'block', 'sequential'))
            if barrier:
                stopped['protected_or_sequential_stop'] += 1
                continue
            if name in eligible:
                side_members[side].add(name)
                if name not in used:
                    used.add(name)
                    ordered.append(name)
            # Every real ordinary gate consumes depth even when ineligible.
            queue.append((ordinal, seq, pos + direction, depth + 1, direction, lo, hi, side))
        if ordered:
            result[ep] = tuple(ordered)
            source, reason = 'reported_negative_path', None
        else:
            result[ep] = tuple(n for n in structural_frontiers.get(ep, ())
                               if n in eligible and n not in protected)[:max_frontier_cells]
            source = 'structural_fallback'
            reason = 'no_usable_reported_frontier' if grouped.get(ep) else 'no_usable_negative_path'
        rows.append({'endpoint': ep, 'debt_ns': -negatives[ep], 'source': source,
                     'fallback_reason': reason, 'native_path_count': len(grouped.get(ep, ())),
                     'data_boundary_reasons':dict(boundary_reasons),
                     'side_member_counts':{k:len(v) for k,v in side_members.items()},
                     'frontier_cells': len(result[ep]), 'visited_path_points': visited,
                     'pending_traversal_truncated': bool(queue), 'stops': dict(stopped)})
    observed = [r['endpoint'] for r in rows if r['source'] == 'reported_negative_path']
    return result, {'policy': 'bidirectional_reported_short_segments_with_structural_fallback',
                    'observation_id': observation_id, 'observed_endpoints': observed,
                    'negative_endpoints': len(negatives), 'rows': rows,
                    'observed_endpoint_debt_ns': sum(r['debt_ns'] for r in rows if r['source'] == 'reported_negative_path'),
                    'fallback_endpoint_debt_ns': sum(r['debt_ns'] for r in rows if r['source'] == 'structural_fallback'),
                    'discarded_paths': dict(discarded), 'coverage_is_not_predicted_gain': True}
