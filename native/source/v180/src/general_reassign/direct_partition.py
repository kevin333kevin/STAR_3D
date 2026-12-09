"""Direct pin capacitance only; no geometry, LUT propagation or acceptance gate.

groups: existing inventory.component_groups(data) records (HBT-transparent).
libraries: master -> existing Library, exposing input_cap_ff(master,pin,edge).
tier_of: callable(master) bound to caller's actual suffix mapping.
hbt_inputs: tier -> {master, input_pin}, supplied from verified native convention.
Full maps are B-relative overrides; parent is also a full B-relative map.
"""
from collections import defaultdict, OrderedDict
from math import isfinite


class DirectPinPartitions:
    def __init__(self, data, groups, libraries, tier_of, hbt_inputs, *, cache_entries=2048):
        self.data, self.libs, self.tier = data, libraries, tier_of
        self.hbt_inputs = hbt_inputs
        self.groups = list(groups)
        self.incidence = defaultdict(set)
        self.cap_cache = {}
        self.partition_cache = OrderedDict()
        self.cache_entries = max(0, int(cache_entries))
        self.cache_hits = self.cache_misses = 0
        self.group_names = []
        for i, group in enumerate(self.groups):
            self.group_names.append(tuple(sorted({p['name'] for p in group['endpoints'] if p['kind'] == 'I'})))
            for pin in group['endpoints']:
                if pin['kind'] == 'I':
                    self.incidence[pin['name']].add(i)

    def touched(self, *maps):
        scope, unknown = set(), []
        for mapping in maps:
            for name, master in mapping.items():
                inst = self.data['instances'].get(name)
                if not inst or master not in self.data['masters']:
                    unknown.append({'instance': name, 'reason': 'unknown instance/master'})
                elif master != inst['master']:
                    if not self.incidence.get(name):
                        unknown.append({'instance': name, 'reason': 'missing component incidence'})
                    scope.update(self.incidence.get(name, ()))
        return scope, unknown

    def cap(self, master, pin, edge):
        key = master, pin, edge
        if key not in self.cap_cache:
            value = self.libs[master].input_cap_ff(master, pin, edge)
            if value is None or not isfinite(float(value)) or float(value) < 0:
                raise ValueError('missing/invalid input capacitance')
            self.cap_cache[key] = float(value)
        return self.cap_cache[key]

    def partition(self, i, mapping, edge):
        group = self.groups[i]
        if len(group['hbts']) > 1:
            raise ValueError('multiple HBT component unsupported')
        if any(self.data['nets'][n]['sigtype'] != 'SIGNAL' for n in group['nets']):
            raise ValueError('non-signal component')
        pins = []
        seen = set()
        for p in group['endpoints']:
            if p['kind'] != 'I':
                raise ValueError('external pin tier/load unknown')
            full = (p['name'], p['pin'])
            if full in seen:
                raise ValueError('duplicate physical pin incidence')
            seen.add(full)
            master = mapping.get(p['name'], self.data['instances'][p['name']]['master'])
            io = self.data['masters'][master]['pins'][p['pin']]['io']
            if io != p['io'] or io not in ('INPUT', 'OUTPUT'):
                raise ValueError('pin IO mismatch/unsupported')
            tier = self.tier(master)
            if tier not in self.hbt_inputs:
                raise ValueError('unknown tier/HBT direction')
            pins.append((p, master, tier))
        drivers = [v for v in pins if v[0]['io'] == 'OUTPUT']
        if len(drivers) != 1:
            raise ValueError('component requires one output driver pin')
        driver, dm, dt = drivers[0]
        near, remote = [], []
        for p, master, tier in pins:
            if p['io'] == 'OUTPUT':
                continue
            row = {'pin': p['name']+'/'+p['pin'], 'master': master,
                   'tier': tier, 'io': p['io']}
            if tier == dt:
                # Either arm becoming near requires an actual input cap.
                row['cap_ff'] = self.cap(master, p['pin'], edge)
            else:
                # Optional remote-load reporting must not invalidate direct load.
                try:
                    row['cap_ff'] = self.cap(master, p['pin'], edge)
                except (KeyError, ValueError, TypeError) as exc:
                    row.update(cap_ff=None, cap_unknown=str(exc))
            (near if tier == dt else remote).append(row)
        hbt = self.hbt_inputs[dt]
        hm, hp = hbt['master'], hbt['input_pin']
        if self.data['masters'][hm]['pins'][hp]['io'] != 'INPUT':
            raise ValueError('HBT direction pin is not input')
        hcap = self.cap(hm, hp, edge) if remote else 0.0
        ncap = sum(p['cap_ff'] for p in near)
        return {'driver_pin': driver['name']+'/'+driver['pin'], 'driver_master': dm,
                'driver_tier': dt, 'near': near, 'remote': remote,
                'near_pin_cap_ff': ncap,
                'remote_pin_cap_ff': (sum(p['cap_ff'] for p in remote)
                                      if all(p['cap_ff'] is not None for p in remote) else None),
                'hbt_present': bool(remote), 'hbt_input_master': hm if remote else None,
                'hbt_input_pin': hp if remote else None, 'hbt_input_cap_ff': hcap,
                'direct_pin_cap_ff': ncap+hcap}

    def _compact_partition(self, i, mapping, edge):
        local = tuple((n, mapping[n]) for n in self.group_names[i]
                      if n in mapping and mapping[n] != self.data['instances'][n]['master'])
        key = i, edge, local
        if key in self.partition_cache:
            self.cache_hits += 1
            value = self.partition_cache.pop(key)
            self.partition_cache[key] = value
        else:
            self.cache_misses += 1
            try:
                full = self.partition(i, mapping, edge)
                value = {k: full[k] for k in ('driver_pin', 'direct_pin_cap_ff')}
            except (KeyError, ValueError, TypeError) as exc:
                value = {'unknown': str(exc)}
            if self.cache_entries:
                self.partition_cache[key] = value
                if len(self.partition_cache) > self.cache_entries:
                    self.partition_cache.popitem(last=False)
        if 'unknown' in value:
            raise ValueError(value['unknown'])
        return value

    def score(self, targets, parent=None):
        """Exact direct-cap changes only; unmodified components have zero delta.

        Cache compact partitions by local master state. Never cache complete
        candidate maps or expose mutable cached values to callers.
        """
        parent = {} if parent is None else parent
        _, unknown = self.touched(parent, targets)
        changed = {n for n in set(parent) | set(targets)
                   if n in self.data['instances'] and
                   parent.get(n, self.data['instances'][n]['master']) !=
                   targets.get(n, self.data['instances'][n]['master'])}
        scope = set().union(*(self.incidence.get(n, set()) for n in changed)) if changed else set()
        rows = []
        for i in sorted(scope):
            for edge in ('rise', 'fall'):
                try:
                    before = self._compact_partition(i, parent, edge)
                    after = self._compact_partition(i, targets, edge)
                    rows.append({'component': self.groups[i]['key'], 'polarity': edge,
                        'driver_pin': before['driver_pin'],
                        'reference_direct_pin_cap_ff': before['direct_pin_cap_ff'],
                        'candidate_direct_pin_cap_ff': after['direct_pin_cap_ff'],
                        'delta_direct_pin_cap_ff': after['direct_pin_cap_ff']-before['direct_pin_cap_ff']})
                except (KeyError, ValueError, TypeError) as exc:
                    unknown.append({'component': self.groups[i]['key'], 'polarity': edge, 'reason': str(exc)})
        return {'rows': rows, 'unknown': unknown, 'scope': sorted(scope),
                'reference': 'parent map' if parent else 'B', 'wire_RC_included': False,
                'unchanged_component_deltas_omitted': True, 'timing_prediction': None}

    def measure(self, targets, parent=None, scope=None):
        parent = {} if parent is None else parent
        touched, unknown = self.touched(parent, targets)
        scope = touched if scope is None else set(scope) | touched
        rows = []
        for i in sorted(scope):
            for edge in ('rise', 'fall'):
                try:
                    before = self.partition(i, parent, edge)
                    after = self.partition(i, targets, edge)
                    rows.append({'component': self.groups[i]['key'], 'polarity': edge,
                                 'driver_pin': before['driver_pin'], 'reference': before, 'candidate': after,
                                 'delta_direct_pin_cap_ff': after['direct_pin_cap_ff']-before['direct_pin_cap_ff']})
                except (KeyError, ValueError, TypeError) as exc:
                    unknown.append({'component': self.groups[i]['key'], 'polarity': edge, 'reason': str(exc)})
        return {'rows': rows, 'unknown': unknown, 'scope': sorted(scope),
                'reference': 'parent map' if parent else 'B', 'wire_RC_included': False,
                'timing_prediction': None}


def order_group(index, descriptors, parent=None, *, compact=False):
    """Caller supplies one comparable exploration group in original order.

    Equal rise/fall weights, each physical driver/output counted once per edge.
    Lexicographically minimize summed positive changes, then signed total.
    This risk preference is NOT delay/benefit; stable ties retain original order.
    Any unknown in any member preserves the WHOLE group's existing order.
    """
    rows = list(descriptors)
    contract = {'known_scope': ('changed_component_direct_pin_deltas' if compact else 'full_group_component_union'),
                'unchanged_component_deltas_omitted': compact}
    scope, unknown = index.touched(parent or {}, *(d['targets'] for d in rows))
    features = [index.score(d['targets'], parent) if compact else index.measure(d['targets'], parent, scope) for d in rows]
    if unknown or any(f['unknown'] for f in features):
        return rows, {**contract, 'applied': False, 'reason': 'unknown_group', 'features': features}
    keys = []
    for feature in features:
        ds = [r['delta_direct_pin_cap_ff'] for r in feature['rows']]
        keys.append((0.5*sum(max(0, d) for d in ds), 0.5*sum(ds)))
    order = sorted(range(len(rows)), key=lambda i: keys[i])
    return [rows[i] for i in order], {**contract, 'applied': order != list(range(len(rows))),
        'reason': 'soft_direct_pin_order', 'keys': keys, 'features': features,
        'acceptance_gate': False, 'weighting': 'equal physical output and rise/fall; positive sum then net sum'}
