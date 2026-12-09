"""Choose repair order from mandatory HBT interaction envelopes.

No sample generation, inventory parsing, repair or solver implementation.
"""
from itertools import combinations


def choose_order(mandatory, *, budget, spacing, component_limit, enabled=True):
    event = {'order': 'joint_first', 'reason': 'legacy_default',
             'physical_infeasibility_claim': False}
    if not enabled:
        return event
    if component_limit is None or component_limit <= 0:
        return {**event, 'reason': 'no_existing_component_resource_limit'}
    try:
        if budget < 0 or spacing < 0: raise ValueError('invalid bounds')
        boxes = {}
        for name, r in mandatory.items():
            x, y = r['anchor']; w, h = r['size']
            if w <= 0 or h <= 0: raise ValueError('invalid size')
            boxes[name] = [x-budget, y-budget, x+budget+w, y+budget+h]
    except (KeyError, TypeError, ValueError):
        return {**event, 'reason': 'mandatory_geometry_unknown'}
    parent = {n:n for n in boxes}; size = {n:1 for n in boxes}
    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]; n = parent[n]
        return n
    pairs = 0
    for a,b in combinations(boxes,2):
        pairs += 1; x,y=boxes[a],boxes[b]
        if not (x[0] < y[2]+spacing and y[0] < x[2]+spacing and
                x[1] < y[3]+spacing and y[1] < x[3]+spacing):continue
        a,b=find(a),find(b)
        if a==b:continue
        parent[b]=a; size[a]+=size[b]
        if size[a]>component_limit:
            return {**event,'order':'vacancy_first',
                    'reason':'mandatory_envelope_component_exceeds_existing_point_limit',
                    'component_size_lower_bound':size[a], 'pair_checks':pairs,
                    'component_limit':component_limit}
    return {**event,'reason':'no_mandatory_component_resource_exceedance',
            'pair_checks':pairs,'mandatory_count':len(boxes)}
