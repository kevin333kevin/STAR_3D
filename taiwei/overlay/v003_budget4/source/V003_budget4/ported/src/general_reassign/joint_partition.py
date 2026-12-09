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
        if len(drivers) != 1 or any(p['io'] == 'INOUT' for p in group['endpoints']):
            continue
        fixed_port = drivers[0]['kind'] == 'B'
        if fixed_port and data.get('interconnect_model') != 'taiwei_signal_nets':
            continue
        driver = drivers[0]['name']
        if not fixed_port and (driver not in movable or not incidence.get(driver)):
            continue
        receivers = {p['name'] for p in group['endpoints']
                     if p['kind'] == 'I' and p['io'] == 'INPUT' and (fixed_port or p['name'] != driver)}
        candidates = {name for name in receivers if name in movable}
        if not candidates:
            continue
        exposure_pins = None
        if fixed_port:
            covered = {}
            for name in candidates:
                covered.update(incidence.get(name, {}))
            if not covered:
                continue
            worst_debt = max((-float(s) for s in slacks.values()
                              if s is not None and isfinite(float(s)) and s < 0), default=0)
            ordered = sorted(candidates, key=lambda n: (
                -int(any(d == worst_debt for d in incidence.get(n, {}).values())),
                -sum(incidence.get(n, {}).values()), -delays[n], n))
            names = ordered[:size]
            driver_pin = driver
            observed_delay = max((delays[n] for n in candidates), default=0)
            exposure_pins = sorted({name + '/' + pin for name in candidates
                for pin, meta in data['masters'][data['instances'][name]['master']]['pins'].items()
                if meta['io'] == 'OUTPUT'})
        else:
            covered = incidence[driver]
            driver_tier = tier(data['instances'][driver]['master'], suffixes)
            ordered = sorted(candidates, key=lambda n: (
                -sum(incidence.get(n, {}).values()),
                tier(data['instances'][n]['master'], suffixes) == driver_tier, n))
            names = [driver] + ordered[:size-1]
            driver_pin = driver + '/' + drivers[0]['pin']
            observed_delay = delays[driver]
        debt = sum(covered.values())
        ranked.append(((-debt, -observed_delay, group['key']), group, names, debt,
                       driver_pin, driver, fixed_port, covered, exposure_pins))
    ranked.sort(key=lambda row: row[0])
    selection = {'lanes': {}, 'scores': {}}
    if options.get('window_selection') == 'stage_exposure_split':
        from .stage_exposure import NativeStageExposure
        from .stage_window_selector import select_windows
        observation = NativeStageExposure(paths, {'max': slacks}, data,
            control_terminals=control_terminals, observation_id='fixed_B',
            path_observation_id='fixed_B', endpoint_observation_id='fixed_B')
        window_rows = [{'component': row[1]['key'], 'driver_pin': row[4],
                        **({'exposure_output_pins': row[8]} if row[6] else {}), 'payload': row}
                       for row in ranked]
        selected, selection = select_windows(window_rows, slacks, observation.paths, windows)
        ranked = [row['payload'] for row in selected]
    output, seen = [], set()
    for _, group, names, debt, driver_pin, driver, fixed_port, covered, exposure_pins in ranked[:windows]:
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
                driver_moved = not fixed_port and driver in targets
                receiver_moved = len(chosen) - int(driver_moved)
                receiver_count = len(names) - int(not fixed_port)
                receiver_class = ('none' if not receiver_moved else
                                  'all' if receiver_moved == receiver_count else 'some')
                feature = None
                load_key = (0.0, 0.0)
                known = None
                if load_index is not None and not fixed_port:
                    from general_reassign.bulk_load_order import summary
                    feature = summary(load_index.score(targets, {}))
                    known = bool(feature['known'])
                    if known:
                        load_key = (feature['positive_delta_ff'], feature['signed_delta_ff'])
                signature = _partition_signature(data, group, targets, suffixes)
                category = (driver_moved, receiver_class, signature['crossing'], known)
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
                'covered_endpoints': sorted(covered),
                'coverage_is_not_predicted_gain': True,
                'capacity_compensation_pending': True,
                'complete_native_transaction_required': True,
                'fixed_B_reconstruction': True,
            }
            if fixed_port:
                evidence.update(driver_kind='B', fixed_source=True,
                    input_port_geometry_preserved=True,
                    receiver_stage_exposure_pins=exposure_pins,
                    port_tier_and_waveform_model='unknown; native evaluation required',
                    direct_pin_load_scope='not modeled for native primary input')
            value = {'family': 'joint_partition', 'targets': targets,
                     'lane': 'tns' if len(covered) > 1 else 'wns',
                     'lane_score': debt, 'source': 'current_invocation_native_early_paths',
                     'rationale': 'joint mixed driver/receiver tier assignment over an explicit-HBT logical net',
                     'joint_partition_evidence': evidence}
            if fixed_port:
                value['rationale'] = 'ordinary receiver tier assignment with a fixed native signal input port'
            token = digest(value)
            output.append({**value, 'candidate_id': 'c_'+token[:20], 'descriptor_digest': token})
            if len(output) >= cap:
                return output
    return output


def _partition_signature(data, group, targets, suffixes):
    drivers = [p for p in group['endpoints'] if p['kind'] == 'I' and p['io'] == 'OUTPUT']
    if not drivers:
        ports = [p for p in group['endpoints'] if p['kind'] == 'B' and p['io'] == 'INPUT']
        if data.get('interconnect_model') != 'taiwei_signal_nets' or len(ports) != 1:
            raise ValueError('component has no supported fixed source')
        receivers = [p for p in group['endpoints'] if p['kind'] == 'I' and p['io'] == 'INPUT']
        counts = defaultdict(int)
        for pin in receivers:
            side = tier(targets.get(pin['name'], data['instances'][pin['name']]['master']), suffixes)
            counts[side or 'unknown'] += 1
        return {'near_receiver_pins': 0, 'remote_receiver_pins': 0,
                'unknown_receiver_pins': len(receivers), 'driver_tier': None,
                'receiver_tier_counts': dict(sorted(counts.items())),
                'port_driver_fixed': True, 'crossing': 'unknown'}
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
