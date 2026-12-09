"""Direct-pin-load companion discovery; no RC/STA estimate or admission gate."""
from .direct_partition import DirectPinPartitions, order_group
from .inventory import component_groups, tier


def build_index(data, libraries, entry, options):
    from collections import defaultdict
    suffixes = entry['tier_master_suffixes']
    groups = component_groups(data, hbt_masters=entry['constraints']['hbt']['masters'])
    choices = defaultdict(set)
    # Same native connection convention as LaunchBoundaries. Do not infer
    # direction from an instance name retained after a master replacement.
    for group in groups:
        drivers = [p for p in group['endpoints'] if p['io'] == 'OUTPUT']
        if len(drivers) != 1 or drivers[0]['kind'] != 'I' or len(group['hbts']) != 1:
            continue
        driver = drivers[0]
        h = group['hbts'][0]
        master = data['instances'][h]['master']
        dt = tier(data['instances'][driver['name']]['master'], suffixes)
        for pin, meta in data['hbt_pins'][h].items():
            if meta.get('net') == driver['net'] and data['masters'][master]['pins'][pin]['io'] == 'INPUT':
                choices[dt].add((master, pin))
    inputs = {t: {'master': next(iter(values))[0], 'input_pin': next(iter(values))[1]}
              for t, values in choices.items() if len(values) == 1}
    return DirectPinPartitions(data, groups, libraries, lambda m: tier(m, suffixes), inputs,
                               cache_entries=options.get('component_cache_entries', 2048))


def summary(feature):
    deltas = [r['delta_direct_pin_cap_ff'] for r in feature['rows']]
    known = not feature['unknown']
    return {'known': known, 'known_scope': 'changed_component_direct_pin_deltas',
            'unchanged_component_deltas_omitted': feature.get('unchanged_component_deltas_omitted', False),
            'positive_delta_ff': 0.5*sum(max(0, d) for d in deltas) if known else None,
            'negative_delta_ff': 0.5*sum(min(0, d) for d in deltas) if known else None,
            'signed_delta_ff': 0.5*sum(deltas) if known else None,
            'observed_driver_outputs': len({r['driver_pin'] for r in feature['rows']}),
            'unknown_records': len(feature['unknown']), 'reference': feature['reference'],
            'weighting': 'equal output and rise/fall; positive then signed',
            'wire_RC_included': False, 'timing_prediction': None, 'acceptance_gate': False}


class LoadStateOrder:
    def __init__(self, index, cells, pairs, parent):
        self.index, self.cells, self.pairs, self.parent = index, cells, pairs, dict(parent)
        self.calls = self.reordered = self.unknown_groups = 0

    def targets(self, names):
        return {n: self.pairs[self.cells[n]['master']] for n in names}

    def __call__(self, states):
        rows = [{'targets': self.targets(names), 'position': i} for i, names in enumerate(states)]
        ordered, event = order_group(self.index, rows, self.parent, compact=True)
        self.calls += 1
        self.reordered += bool(event['applied'])
        self.unknown_groups += event['reason'] == 'unknown_group'
        return [row['position'] for row in ordered]

    def evidence(self, names):
        return summary(self.index.score(self.targets(names), self.parent))

    def stats(self):
        return {'known_scope': 'changed_component_direct_pin_deltas',
                'unchanged_component_deltas_omitted': True, 'comparison_groups': self.calls, 'reordered_groups': self.reordered,
                'unknown_groups_preserved': self.unknown_groups}
