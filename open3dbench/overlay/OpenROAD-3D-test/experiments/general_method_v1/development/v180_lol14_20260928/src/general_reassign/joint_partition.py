"""Bounded pre-route driver/receiver joint tier assignments.

Copyable module: depends only on the public general_reassign inventory helpers.
Candidate descriptors require downstream capacity completion and native validation.
There is no timing-benefit gate and no runtime filesystem/design-name access.
"""
from collections import defaultdict
from itertools import combinations
from math import isfinite

from general_reassign.common import digest
from general_reassign.inventory import HBT_MASTERS, component_groups, tier
from general_reassign.topology import paired_master


def _bound(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError('%s must be in [1,%d]' % (key, ceiling))
    return value


def generate_joint_partition_descriptors(data, paths, endpoint_slacks, eligible,
                                         suffixes, options, load_index=None, control_terminals=()):
    """Enumerate mixed subsets of bounded critical-driver fanout windows.

    options defaults: max_windows=8, max_window_cells=8,
    states_per_window=256, variants_per_window=8, descriptor_cap=64.
    states_per_window bounds evaluated nonempty assignments; cardinality layers
    ensure both low-order and joint moves, not a low-bit binary prefix bias.
    All names are opaque identifiers used only for topology joins/stable ties.
    """
    windows = _bound(options, 'max_windows', 8, 128)
    size = _bound(options, 'max_window_cells', 8, 12)
    state_cap = _bound(options, 'states_per_window', 256, 4095)
    per_window = _bound(options, 'variants_per_window', 8, 128)
    cap = _bound(options, 'descriptor_cap', 64, 4096)
    if size < 2:
        raise ValueError('joint partition needs driver plus receiver')
    slacks = endpoint_slacks.get('max', endpoint_slacks)
    movable = {}
    for name in set(eligible):
        inst = data['instances'].get(name)
        if not inst or inst['master'] in HBT_MASTERS:
            continue
        dest = paired_master(inst['master'], suffixes)
        if dest is not None and dest in data['masters'] and dest != inst['master']:
            movable[name] = dest
    incidence = defaultdict(dict)
    delays = defaultdict(float)
    for path in paths:
        if path.get('mode', 'max') != 'max':
            continue
        endpoint = path.get('endpoint')
        slack = slacks.get(endpoint)
        if slack is None or not isfinite(float(slack)) or slack >= 0:
            continue
        for name in set(path.get('cells', ())):
            incidence[name][endpoint] = -float(slack)
        for arc in path.get('arcs', ()):
            name = arc.get('instance')
            delay = arc.get('delay_ns', 0)
            if name is not None and delay is not None and isfinite(float(delay)):
                delays[name] = max(delays[name], float(delay))
    ranked = []
    for group in component_groups(data):
        if any(data['nets'][n]['sigtype'] != 'SIGNAL' for n in group['nets']):
            continue
        drivers = [p for p in group['endpoints'] if
                   (p['kind'] == 'I' and p['io'] == 'OUTPUT') or
                   (p['kind'] == 'B' and p['io'] == 'INPUT')]
        if len(drivers) != 1 or drivers[0]['kind'] != 'I':
            continue
        driver = drivers[0]['name']
        if driver not in movable or not incidence.get(driver):
            continue
        receivers = {p['name'] for p in group['endpoints']
                     if p['kind'] == 'I' and p['io'] == 'INPUT' and p['name'] != driver}
        candidates = {name for name in receivers if name in movable}
        if not candidates:
            continue
        debt = sum(incidence[driver].values())
        driver_tier = tier(data['instances'][driver]['master'], suffixes)
        ordered = sorted(candidates, key=lambda n: (
            -sum(incidence.get(n, {}).values()),
            tier(data['instances'][n]['master'], suffixes) == driver_tier, n))
        names = [driver] + ordered[:size-1]
        driver_pin = driver + '/' + drivers[0]['pin']
        ranked.append(((-debt, -delays[driver], group['key']), group, names, debt, driver_pin))
    ranked.sort(key=lambda row: row[0])
    selection = {'lanes': {}, 'scores': {}}
    if options.get('window_selection') == 'stage_exposure_split':
        from .stage_exposure import NativeStageExposure
        from .stage_window_selector import select_windows
        observation = NativeStageExposure(paths, {'max': slacks}, data,
            control_terminals=control_terminals, observation_id='fixed_B',
            path_observation_id='fixed_B', endpoint_observation_id='fixed_B')
        window_rows = [{'component': row[1]['key'], 'driver_pin': row[4], 'payload': row}
                       for row in ranked]
        selected, selection = select_windows(window_rows, slacks, observation.paths, windows)
        ranked = [row['payload'] for row in selected]
    output, seen = [], set()
    for _, group, names, debt, driver_pin in ranked[:windows]:
        driver = names[0]
        rows = []
        # Interleave cardinalities: bounded enumeration sees joint states even
        # when a large window exceeds its state budget.
        layers = [iter(combinations(names, count)) for count in range(1, len(names)+1)]
        while layers and len(rows) < state_cap:
            live = []
            for layer in layers:
                chosen = next(layer, None)
                if chosen is None:
                    continue
                live.append(layer)
                targets = {n: movable[n] for n in chosen}
                receiver_moved = len(chosen) - int(driver in targets)
                receiver_class = ('none' if not receiver_moved else
                                  'all' if receiver_moved == len(names)-1 else 'some')
                feature = None
                load_key = (0.0, 0.0)
                known = None
                if load_index is not None:
                    from general_reassign.bulk_load_order import summary
                    feature = summary(load_index.score(targets, {}))
                    known = bool(feature['known'])
                    if known:
                        load_key = (feature['positive_delta_ff'], feature['signed_delta_ff'])
                signature = _partition_signature(data, group, targets, suffixes)
                category = (driver in targets, receiver_class, signature['crossing'], known)
                rows.append((category, (*load_key, len(chosen), tuple(sorted(chosen))),
                             targets, feature, signature))
                if len(rows) >= state_cap:
                    break
            layers = live
        # Round robin assignment classes: soft load ordering cannot erase every
        # driver-preserving, receiver-only, or partial-receiver alternative.
        classes = defaultdict(list)
        for row in rows:
            classes[row[0]].append(row)
        for bucket in classes.values():
            bucket.sort(key=lambda row: row[1])
        keys = sorted(classes, key=repr)
        selected = []
        while keys and len(selected) < per_window:
            live = []
            for key in keys:
                bucket = classes[key]
                if not bucket:
                    continue
                selected.append(bucket.pop(0))
                if bucket:
                    live.append(key)
                if len(selected) >= per_window:
                    break
            keys = live
        for category, _, targets, feature, signature in selected:
            identity = tuple(sorted(targets.items()))
            if identity in seen:
                continue
            seen.add(identity)
            evidence = {
                'driver': driver, 'logical_component': group['key'],
                'driver_pin': driver_pin,
                'window_selection_lane': selection['lanes'].get(group['key'], 'coverage'),
                'window_stage_exposure': selection['scores'].get(group['key']),
                'stage_supported_debt_fraction': selection.get('supported_debt_fraction'),
                'physical_nets': list(group['nets']), 'explicit_hbts': list(group['hbts']),
                'window_cells': names, 'enumerated_states': len(rows),
                'driver_moved': category[0], 'receiver_subset': category[1],
                'before_partition': _partition_signature(data, group, {}, suffixes),
                'after_partition': signature, 'direct_pin_load': feature,
                'direct_pin_load_scope': 'primary_map_before_capacity_donors',
                'covered_endpoints': sorted(incidence[driver]),
                'coverage_is_not_predicted_gain': True,
                'capacity_compensation_pending': True,
                'complete_native_transaction_required': True,
                'fixed_B_reconstruction': True,
            }
            value = {'family': 'joint_partition', 'targets': targets,
                     'lane': 'tns' if len(incidence[driver]) > 1 else 'wns',
                     'lane_score': debt, 'source': 'current_invocation_native_early_paths',
                     'rationale': 'joint mixed driver/receiver tier assignment over an explicit-HBT logical net',
                     'joint_partition_evidence': evidence}
            token = digest(value)
            output.append({**value, 'candidate_id': 'c_'+token[:20], 'descriptor_digest': token})
            if len(output) >= cap:
                return output
    return output


def _partition_signature(data, group, targets, suffixes):
    drivers = [p for p in group['endpoints'] if p['kind'] == 'I' and p['io'] == 'OUTPUT']
    driver = drivers[0]['name']
    dt = tier(targets.get(driver, data['instances'][driver]['master']), suffixes)
    counts = {'near_receiver_pins': 0, 'remote_receiver_pins': 0,
              'unknown_receiver_pins': 0, 'driver_tier': dt}
    for pin in group['endpoints']:
        if pin['kind'] == 'I' and pin['io'] == 'OUTPUT':
            continue
        rt = (tier(targets.get(pin['name'], data['instances'][pin['name']]['master']), suffixes)
              if pin['kind'] == 'I' else None)
        key = ('unknown_receiver_pins' if rt is None else
               'near_receiver_pins' if rt == dt else 'remote_receiver_pins')
        counts[key] += 1
    counts['crossing'] = ('unknown' if counts['unknown_receiver_pins'] else
                          'retained' if counts['remote_receiver_pins'] else 'absent')
    return counts
