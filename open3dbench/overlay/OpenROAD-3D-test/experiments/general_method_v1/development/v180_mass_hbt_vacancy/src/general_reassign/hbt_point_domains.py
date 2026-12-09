"""Rebuild finite point domains inside exact free regions on origin phases."""
from bisect import bisect_left, bisect_right
from .hbt_free_regions import free_regions
from .hbt_grid import integer, origin_grid, on_grid


def floor_phase(value, step, residue):
    return residue + ((value-residue)//step)*step


def ceil_phase(value, step, residue):
    return residue - ((residue-value)//step)*step


def closest(value, lo, hi, step, residue):
    options = [min(hi, max(lo, p)) for p in (
        floor_phase(value, step, residue), ceil_phase(value, step, residue))]
    return min(options, key=lambda p: (abs(p-value), p))


def region_points(rect, anchor, budget, grid, contact_x=(), contact_y=()):
    """Nearest, L1-reachable extremes, then projected contact cross-products.

    Returns an empty list iff this rectangle has no grid origin within L1.
    Never rounds a selected solution or resets the anchor.
    """
    g, rx, ry = grid
    ax, ay = anchor
    a, b, c, d = rect
    a, c = ceil_phase(a, g, rx), floor_phase(c, g, rx)
    b, d = ceil_phase(b, g, ry), floor_phase(d, g, ry)
    if a > c or b > d: return []
    nx, ny = closest(ax, a, c, g, rx), closest(ay, b, d, g, ry)
    if abs(nx-ax)+abs(ny-ay) > budget: return []
    # Exact coordinate projections of rectangle ∩ lattice ∩ original diamond.
    a = max(a, ceil_phase(ax-budget+abs(ny-ay), g, rx))
    c = min(c, floor_phase(ax+budget-abs(ny-ay), g, rx))
    b = max(b, ceil_phase(ay-budget+abs(nx-ax), g, ry))
    d = min(d, floor_phase(ay+budget-abs(nx-ax), g, ry))
    key = lambda p: (abs(p[0]-ax)+abs(p[1]-ay), p)
    extremes = set()
    for x in (a, c):
        rem = budget-abs(x-ax)
        lo, hi = max(b, ceil_phase(ay-rem, g, ry)), min(d, floor_phase(ay+rem, g, ry))
        if lo <= hi: extremes.update(((x, lo), (x, hi)))
    for y in (b, d):
        rem = budget-abs(y-ay)
        lo, hi = max(a, ceil_phase(ax-rem, g, rx)), min(c, floor_phase(ax+rem, g, rx))
        if lo <= hi: extremes.update(((lo, y), (hi, y)))
    def axis_points(values, lo, hi, residue, original):
        points = {lo, hi, closest(original, lo, hi, g, residue)}
        for value in values:
            for v in (floor_phase(value, g, residue), ceil_phase(value, g, residue)):
                if lo <= v <= hi: points.add(v)
        return sorted(points)
    xs = axis_points(contact_x, a, c, rx, ax)
    ys = axis_points(contact_y, b, d, ry, ay)
    interior = {(x, y) for x in xs for y in ys if abs(x-ax)+abs(y-ay) <= budget}
    priority = list(dict.fromkeys([(nx, ny)] + sorted(extremes, key=key)))
    return priority + sorted(interior-set(priority), key=key)


def generate_point_domains(mobile, fixed, die, *, spacing, margin, budget,
                           point_limit=128, region_diversity=True):
    """Caller supplies actual oriented sizes and per-mobile origin_grid."""
    try:
        if integer(point_limit) <= 0: raise ValueError('positive point limit required')
        integer(budget)
        grids = {name: origin_grid(r) for name, r in mobile.items()}
    except (KeyError, TypeError, ValueError) as exc:
        return {'status': 'unsupported', 'reason': 'missing_or_invalid_origin_grid: '+str(exc), 'placements': None}
    regions, xs, ys = {}, set(), set()
    for name, r in mobile.items():
        ax, ay = r['anchor']; w, h = r['size']
        bounds = [max(die[0]+margin, ax-budget), max(die[1]+margin, ay-budget),
                  min(die[2]-margin-w, ax+budget), min(die[3]-margin-h, ay+budget)]
        regions[name] = free_regions(r['anchor'], r['size'], bounds, fixed.values(), spacing, budget)
        xs.update((ax-w-spacing, ax, ax+w+spacing))
        ys.update((ay-h-spacing, ay, ay+h+spacing))
        for a, b, c, d in regions[name]: xs.update((a, c)); ys.update((b, d))
    xs, ys = sorted(xs), sorted(ys)
    domains, counts = {}, {}
    for name, r in mobile.items():
        lists = []
        g, _, _ = grids[name]
        for rect in regions[name]:
            a, b, c, d = rect
            # Include adjacent contact values whose inward projection can enter
            # the rectangle. No sweep over every grid coordinate is required.
            points = region_points(rect, r['anchor'], budget, grids[name],
                xs[bisect_left(xs, a-g):bisect_right(xs, c+g)],
                ys[bisect_left(ys, b-g):bisect_right(ys, d+g)])
            if points: lists.append(points)
        counts[name] = {'free_rectangles': len(regions[name]), 'grid_reachable_rectangles': len(lists)}
        if not lists:
            return {'status': 'infeasible_in_sample', 'name': name,
                    'reason': 'empty_exact_free_region' if not regions[name] else 'no_grid_origin_in_free_regions_within_L1',
                    'placements': None, 'domain_region_counts': counts,
                    'single_mobile_grid_domain_empty': True}
        all_points = set().union(*[set(ps) for ps in lists])
        if region_diversity:
            anchor = tuple(r['anchor'])
            selected = {anchor} if on_grid(anchor, r) and anchor in all_points else set()
            rank = 0
            while len(selected) < point_limit and any(rank < len(ps) for ps in lists):
                for ps in lists:
                    if rank < len(ps): selected.add(ps[rank])
                    if len(selected) >= point_limit: break
                rank += 1
            domains[name] = sorted(selected)
        else:
            ax, ay = r['anchor']
            domains[name] = sorted(all_points, key=lambda p: (abs(p[0]-ax)+abs(p[1]-ay), p))[:point_limit]
    return {'status': 'ok', 'domains': domains, 'domain_region_counts': counts}
