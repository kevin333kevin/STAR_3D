"""Exact integer origin regions outside fixed spacing obstacles."""


def free_regions(anchor, size, bounds, fixed, spacing, budget):
    """Return inclusive rectangles; their union intersected with L1 is exact.

    Sweep integer x slabs where the active forbidden y intervals are constant.
    Merge adjacent slabs having identical free y intervals. No placement grid.
    """
    lx, ly, ux, uy = bounds
    w, h = size
    forbidden = []
    cuts = {lx, ux + 1}
    for bx, by, br, bt in fixed:
        # Strict bbox overlap becomes inclusive integer forbidden coordinates.
        a, b = max(lx, bx - spacing - w + 1), min(ux, br + spacing - 1)
        c, d = max(ly, by - spacing - h + 1), min(uy, bt + spacing - 1)
        if a <= b and c <= d:
            forbidden.append((a, c, b, d))
            cuts.update((a, b + 1))
    cuts = sorted(cuts)
    rectangles = []
    previous = {}
    for left, next_left in zip(cuts, cuts[1:]):
        right = next_left - 1
        intervals = sorted((c, d) for a, c, b, d in forbidden if a <= left <= b)
        free = []
        cursor = ly
        for c, d in intervals:
            if c > cursor:
                free.append((cursor, c - 1))
            cursor = max(cursor, d + 1)
        if cursor <= uy:
            free.append((cursor, uy))
        current = {}
        for bottom, top in free:
            key = (bottom, top)
            if key in previous:
                index = previous[key]
                rectangles[index][2] = right
            else:
                index = len(rectangles)
                rectangles.append([left, bottom, right, top])
            current[key] = index
        previous = current
    ax, ay = anchor
    result=[]
    for left,bottom,right,top in rectangles:
        xd=max(left-ax,0,ax-right);yd=max(bottom-ay,0,ay-top)
        if xd+yd>budget:
            continue
        # Exact coordinate projections of rectangle intersected with the L1
        # diamond. Keep the original diamond constraint in the solver too.
        result.append([max(left,ax-budget+yd),max(bottom,ay-budget+xd),
                       min(right,ax+budget-yd),min(top,ay+budget-xd)])
    return result
