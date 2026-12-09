"""Bounded joint HBT placement from pre-route geometry only."""
from __future__ import annotations

import heapq
from typing import Any

from general_reassign.inventory import is_hbt


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def repair(before: dict[str, Any], after: dict[str, Any], plan: dict[str, Any], *,
           budget_um: float = 10.0, max_blockers: int = 8,
           node_budget: int = 20000, scope_budget: int = 16,
           protected_hbts=(), critical_sites=True, critical_axis_budget=64,
           diagnostics=None, deduplicate_scopes=False, guided_scopes=False,
           per_scope_node_budget=None, point_fallback=None) -> dict[str, Any]:
    """Assign affected HBTs jointly, expanding to recorded local blockers.

    All retained HBT domains use B origins; new domains use their original
    algorithmic anchors. Unassigned mobile HBTs do not occupy temporary sites.
    Bounded failure is a search outcome, never an infeasibility proof.
    """
    dbu = int(before['dbu'])
    budget = int(round(budget_um * dbu))
    working = {n: dict(i) for n, i in after['instances'].items()}
    hbts = {n: i for n, i in working.items() if is_hbt(i)}
    proposed = {e['hbt']['name']: e['hbt'] for e in plan['edits'] if e.get('hbt')}
    affected = set(proposed) & set(hbts)
    protected_hbts = set(protected_hbts)
    touched = affected | {name for edit in plan['edits'] for name in edit.get('old_hbts', [])}
    if touched & protected_hbts:
        raise ValueError('control-distribution HBT cannot enter topology repair scope')
    if not affected:
        return {'instances': working, 'hbts': {}, 'budget_um': budget_um,
                'grid_step_dbu': dbu, 'repair_scope': [], 'expanded_blockers': [], 'nodes': 0}
    from .hbt_phase_constraints import instance_grids, snap_neighbors
    manufacturing_phases = instance_grids(before, hbts)
    masters = after.get('masters', before['masters'])
    sizes = {n: (int(masters[i['master']]['width']), int(masters[i['master']]['height'])) for n, i in hbts.items()}
    max_width = max(w for w, h in sizes.values())
    max_height = max(h for w, h in sizes.values())
    step = max(2 * dbu, budget // 2)
    grid: dict[tuple[int, int], set[str]] = {}
    boxes = {}
    anchors = {}
    for n, i in hbts.items():
        x, y = i['xy']; w, h = sizes[n]
        boxes[n] = (x, y, x + w, y + h)
        grid.setdefault((x // step, y // step), set()).add(n)
        anchors[n] = tuple(before['instances'][n]['xy'] if n in before['instances'] else proposed[n]['xy'])
    die = before['die']
    # Deletions can expose useful sites whose phase differs from a new anchor.
    freed = [tuple(before['instances'][n]['xy']) for e in plan['edits']
             for n in e['old_hbts'] if n not in hbts]
    cache = {}
    domain_stats = diagnostics if diagnostics is not None else {}

    def distance(a, b):
        return abs(a[0] - b[0]) + abs(a[1] - b[1])

    def conflict(a, b):
        return _overlap(a, (b[0] - dbu, b[1] - dbu, b[2] + dbu, b[3] + dbu))

    def domain(n):
        if n in cache:
            return cache[n]
        ax, ay = anchors[n]; w, h = sizes[n]
        points = {(ax + dx, ay + dy) for dx in range(-budget, budget + 1, dbu)
                  for dy in range(-budget, budget + 1, dbu) if abs(dx) + abs(dy) <= budget}
        points.add((ax, ay))
        points.update(xy for xy in freed if distance(xy, (ax, ay)) <= budget)
        if critical_sites:
            nearby = set()
            for gx in range((ax - budget - dbu - max_width) // step, (ax + budget + w + dbu) // step + 1):
                for gy in range((ay - budget - dbu - max_height) // step, (ay + budget + h + dbu) // step + 1):
                    nearby.update(grid.get((gx, gy), ()))
            xs = {ax, die[0] + dbu, die[2] - dbu - w}
            ys = {ay, die[1] + dbu, die[3] - dbu - h}
            for other in nearby - {n}:
                left, bottom, right, top = boxes[other]
                xs.update((left - dbu - w, right + dbu))
                ys.update((bottom - dbu - h, top + dbu))
            xs = sorted((x for x in xs if abs(x - ax) <= budget), key=lambda x: (abs(x - ax), x))
            ys = sorted((y for y in ys if abs(y - ay) <= budget), key=lambda y: (abs(y - ay), y))
            truncated = len(xs) > critical_axis_budget or len(ys) > critical_axis_budget
            xs, ys = xs[:critical_axis_budget], ys[:critical_axis_budget]
            points.update((x, y) for x in xs for y in ys if distance((x, y), (ax, ay)) <= budget)
            # Intersections with the original L1 budget boundary are also
            # geometric critical positions; the budget/anchors do not change.
            for x in xs:
                travel = budget - abs(x - ax)
                points.update(((x, ay - travel), (x, ay + travel)))
            for y in ys:
                travel = budget - abs(y - ay)
                points.update(((ax - travel, y), (ax + travel, y)))
            domain_stats[n] = {'critical_axes_truncated':truncated,
                               'x_axis_count':len(xs), 'y_axis_count':len(ys)}
        if n in manufacturing_phases:
            points = snap_neighbors(points, manufacturing_phases[n])
        result = []
        for x, y in points:
            if distance((x, y), (ax, ay)) > budget:
                continue
            box = (x, y, x + w, y + h)
            if x < die[0] + dbu or y < die[1] + dbu or x + w > die[2] - dbu or y + h > die[3] - dbu:
                continue
            nearby = set()
            # Index stores origins: include neighbors extending into the box
            # from the left/below, not just origins in its expanded rectangle.
            for gx in range((x - dbu - max_width) // step, (x + w + dbu) // step + 1):
                for gy in range((y - dbu - max_height) // step, (y + h + dbu) // step + 1):
                    nearby.update(grid.get((gx, gy), ()))
            blocked = frozenset(o for o in nearby if o != n and conflict(box, boxes[o]))
            result.append((distance((x, y), (ax, ay)), (x, y), box, blocked))
        result.sort(key=lambda r: (r[0], r[1][1], r[1][0]))
        cache[n] = result
        domain_stats.setdefault(n, {})['domain_size'] = len(result)
        return result

    nodes = 0
    scope_trace = []
    def solve(mobile):
        nonlocal nodes
        stop_at = min(node_budget, nodes + per_scope_node_budget) if per_scope_node_budget is not None else node_budget
        domains = {n: [r for r in domain(n) if not (r[3] - mobile)] for n in sorted(mobile)}
        if any(not rs for rs in domains.values()):
            return None
        # A superset envelope remains valid after forward filtering. If an
        # assigned box misses it, every option in this domain is compatible.
        bounds = {n: (min(r[2][0] for r in rs), min(r[2][1] for r in rs),
                      max(r[2][2] for r in rs), max(r[2][3] for r in rs))
                  for n, rs in domains.items()}
        def visit(remaining, assigned):
            nonlocal nodes
            if not remaining:
                return assigned
            if nodes >= stop_at:
                return None
            name = min(remaining, key=lambda n: (len(remaining[n]), n))
            for option in remaining[name]:
                if nodes >= stop_at:
                    return None
                nodes += 1
                reduced = {n: (rs if not conflict(option[2], bounds[n]) else
                               [r for r in rs if not conflict(option[2], r[2])])
                           for n, rs in remaining.items() if n != name}
                if any(not rs for rs in reduced.values()):
                    continue
                found = visit(reduced, {**assigned, name: option})
                if found is not None:
                    return found
            return None
        return visit(domains, {})

    can_move = {n for n, i in hbts.items() if n in before['instances'] and n not in protected_hbts
                and not i.get('dont_touch') and i.get('status') not in {'LOCKED', 'FIRM', 'COVER'}}
    def priority(extra):
        if not guided_scopes:
            return (len(extra),)
        mobile = affected | set(extra)
        counts = [sum(not (r[3] - mobile) for r in domain(n)) for n in sorted(mobile)]
        # Empty domains must be repaired before search can assign anything.
        # Other terms guide bounded exploration; they prove no feasibility.
        return (sum(c == 0 for c in counts), sum(1 / (1 + c) for c in counts), len(extra))

    queue = [(priority(()), ())]
    seen = {()}; scopes = 0; solution = None; mobile = affected
    while queue and scopes < scope_budget and nodes < node_budget:
        _, extra = heapq.heappop(queue)
        mobile = affected | set(extra); scopes += 1
        start_nodes = nodes
        solution = solve(mobile)
        scope_trace.append({'extra':list(extra), 'nodes':nodes-start_nodes, 'solved':solution is not None})
        if solution is not None:
            break
        # Expand using actual intersecting blockers of a constrained variable.
        # Include blockers of blockers if necessary, with one shared bound.
        constrained = sorted(mobile, key=lambda n: (sum(not (r[3] - mobile) for r in domain(n)), n))
        choices = []
        for n in constrained:
            for option in domain(n):
                blockers = option[3] - mobile
                if not blockers or not blockers <= can_move:
                    continue
                expanded = tuple(sorted(set(extra) | blockers))
                if len(expanded) <= max_blockers and expanded not in seen:
                    choices.append((len(expanded), option[0], expanded))
            if choices:
                break
        ordered = sorted(choices)
        if deduplicate_scopes:
            # Many positions expose the same blockers. They are one scope,
            # and must not consume the expansion quota repeatedly.
            unique = {}
            for item in ordered:
                unique.setdefault(item[2], item)
            ordered = list(unique.values())
        for _, _, expanded in ordered[:scope_budget]:
            if expanded not in seen:
                seen.add(expanded)
                heapq.heappush(queue, (priority(expanded), expanded))
    if solution is None:
        domain_stats['_search'] = {'nodes':nodes, 'scopes':scopes, 'scope_trace':scope_trace}
        if point_fallback and point_fallback.get('enabled',False):
            from .hbt_point_repair import repair as repair_points
            result=repair_points(before,after,plan,budget_um=budget_um,max_blockers=max_blockers,
                                 protected_hbts=protected_hbts,config=point_fallback)
            result['prior_joint_search']={'nodes':nodes,'scopes':scopes,'scope_trace':scope_trace}
            return result
        raise ValueError(f'HBT local legalization failed within {budget_um}um: bounded joint search; scopes={scopes}, nodes={nodes}')

    records = {}
    for n, option in sorted(solution.items()):
        current = list(hbts[n]['xy']); xy = list(option[1])
        working[n]['xy'] = xy; working[n]['box'] = list(option[2])
        records[n] = {'before_xy': current, 'anchor_xy': list(anchors[n]), 'after_xy': xy,
                      'travel_um': distance(current, xy) / dbu, 'reference_displacement_um': option[0] / dbu,
                      'budget_um': budget_um, 'role': 'topology_affected' if n in affected else 'local_blocker',
                      'reference': 'fixed_B_origin' if n in before['instances'] else 'original_algorithmic_anchor'}
    return {'instances': working, 'hbts': records, 'budget_um': budget_um, 'grid_step_dbu': dbu,
            'critical_geometry_sites':critical_sites, 'critical_axis_budget':critical_axis_budget,
            'domain_statistics':domain_stats,
            'scope_trace':scope_trace, 'deduplicate_scopes':deduplicate_scopes,
            'guided_scopes':guided_scopes, 'per_scope_node_budget':per_scope_node_budget,
            'repair_scope': sorted(mobile), 'expanded_blockers': sorted(mobile - affected),
            'nodes': nodes, 'scopes': scopes, 'node_budget': node_budget, 'scope_budget': scope_budget}
