"""Normalize native endpoint/pin graphs for bounded frontier search.

Only actual HBT components are transparent; no hierarchy/name heuristics.
"""
from collections import defaultdict

from general_reassign.inventory import component_groups, is_hbt, tier
from general_reassign.topology import paired_master


def native_frontier_inputs(data, endpoint_slacks, *, suffixes, eligible, protected, capacity_fraction, reported_endpoints=(), reported_cells=()):
    eligible, protected = set(eligible), set(protected)
    reported_cells = set(reported_cells)
    pairs = {}
    for name in data['masters']:
        other = paired_master(name, suffixes)
        if other in data['masters']:
            pairs[name] = other
    cells = {}
    baseline_area = {name: 0 for name in suffixes}
    for name, inst in data['instances'].items():
        if is_hbt(inst):
            continue
        source = tier(inst['master'], suffixes)
        box = inst['box']
        area = max(0, box[2] - box[0]) * max(0, box[3] - box[1])
        if source in baseline_area:
            baseline_area[source] += area
        other = pairs.get(inst['master'])
        target_model = data['masters'].get(other, {})
        cells[name] = {**inst, 'tier': source, 'paired_master': other,
            'paired_tier': tier(other, suffixes) if other else None,
            'area_dbu2': area, 'paired_width_dbu': target_model.get('width'),
            'paired_height_dbu': target_model.get('height'),
            'protected': name in protected, 'eligible': name in eligible,
            'timing_supported': name in reported_cells}

    predecessors, adjacency = defaultdict(set), defaultdict(set)
    endpoint_sources = {}
    endpoint_keys = {name for name, slack in endpoint_slacks['max'].items() if slack < 0}
    groups_without_unique_driver = 0
    for group in component_groups(data):
        drivers = {p['name'] for p in group['endpoints'] if p['kind'] == 'I' and p['io'] == 'OUTPUT'}
        if len(drivers) != 1:
            groups_without_unique_driver += 1
            continue
        driver, = drivers
        for pin in group['endpoints']:
            endpoint = pin['name'] + '/' + pin['pin'] if pin['kind'] == 'I' else pin['name']
            if endpoint in endpoint_keys:
                endpoint_sources[endpoint] = {driver}
            if pin['kind'] == 'I' and pin['io'] == 'INPUT' and pin['name'] != driver:
                receiver = pin['name']
                predecessors[receiver].add(driver)
                adjacency[driver].add(receiver)
                adjacency[receiver].add(driver)
    reported = set(reported_endpoints)
    rows = [{'endpoint': name, 'slack': slack, 'mode': 'max', 'constrained': True, 'reported': name in reported}
            for name, slack in sorted(endpoint_slacks['max'].items()) if slack < 0]
    core = data['core']
    core_area = (core[2] - core[0]) * (core[3] - core[1])
    return {'cells': cells, 'pairs': pairs,
            'predecessors': {n: sorted(v) for n, v in predecessors.items()},
            'adjacency': {n: sorted(v) for n, v in adjacency.items()},
            'endpoint_sources': {n: sorted(endpoint_sources.get(n, ())) for n in sorted(endpoint_keys)},
            'endpoint_rows': rows, 'movable': sorted(eligible), 'protected': sorted(protected),
            'baseline_area': baseline_area,
            'capacity_limits': {t: int(core_area * fraction) for t, fraction in capacity_fraction.items()},
            'diagnostics': {'negative_endpoints_without_driver_source': sum(r['endpoint'] not in endpoint_sources for r in rows),
                            'groups_without_unique_ordinary_driver': groups_without_unique_driver,
                            'ordinary_count': len(cells), 'master_catalog_count': len(data['masters']),
                            'directed_combination_edges': sum(map(len, predecessors.values())),
                            'native_HBT_incidence_only': True}}
