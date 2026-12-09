"""Exact logical-cut observations for soft capacity ties, never a legality gate."""
from collections import Counter, defaultdict
from itertools import groupby

from .inventory import component_groups, tier
from .topology import paired_master


def _decorate(rows, primary_key, old_tail):
    return sorted([(row, primary_key(row), old_tail(row)) for row in rows],
                  key=lambda item: (item[1], item[2]))


def _tie_decorated(ordered, feature, equivalence):
    # Ordered triples preserve stable original order on exact key ties.
    classes = defaultdict(list)
    for i, (row, primary, tail) in enumerate(ordered):
        classes[(primary, equivalence(row))].append(i)
    for positions in classes.values():
        if len(positions) < 2: continue
        values = [(ordered[i], feature(ordered[i][0])) for i in positions]
        if any(f is None for _, f in values): continue
        values.sort(key=lambda pair: (pair[1]['delta'], pair[1]['created'], pair[0][2]))
        for i, (item, _) in zip(positions, values): ordered[i] = item
    return [item[0] for item in ordered]


def topology_ties(rows, primary_key, old_tail, feature, equivalence=lambda row: ()):
    return _tie_decorated(_decorate(rows, primary_key, old_tail), feature, equivalence)


def leading_topology_ties(rows, primary_key, old_tail, feature, equivalence, width):
    """Keep whole leading primary classes exactly as old state-branch code.

    Do not slice a tied class before observing all members/unknowns. Pressure
    half reservation and distinct-name filling stay in the original caller.
    """
    best = []
    for _, group in groupby(_decorate(rows, primary_key, old_tail), key=lambda item:item[1]):
        best.extend(_tie_decorated(list(group), feature, equivalence))
        if len(best) >= width: break
    return best


class CapacityBoundaries:
    def __init__(self, data, suffixes):
        self.data = data
        self.suffixes = suffixes
        self.incidence = defaultdict(Counter)
        self.base = []
        self.valid = []
        self._baseline_marginals = {}
        # Missing topology in a lightweight caller gives unknown, not zero.
        self.groups = component_groups(data) if 'nets' in data and 'hbt_pins' in data else []
        for i, group in enumerate(self.groups):
            counts = Counter()
            drivers = 0
            valid = len(group['hbts']) <= 1
            for pin in group['endpoints']:
                if pin['kind'] != 'I':
                    valid = False
                    continue
                name = pin['name']
                inst = data['instances'].get(name, {})
                source = tier(inst.get('master', ''), suffixes)
                self.incidence[name][i] += 1
                counts[source] += 1
                valid &= source is not None and pin['io'] in ('INPUT', 'OUTPUT')
                drivers += pin['io'] == 'OUTPUT'
            valid &= drivers == 1 and all(data['nets'][n]['sigtype'] == 'SIGNAL' for n in group['nets'])
            valid &= self.needed(counts) == bool(group['hbts'])
            self.base.append(counts)
            self.valid.append(bool(valid))

    @staticmethod
    def needed(counts):
        return sum(value > 0 for value in counts.values()) > 1

    def context(self, assignment):
        counts = {}
        known = True
        for name, master in assignment.items():
            inst = self.data['instances'].get(name)
            source = tier(inst['master'], self.suffixes) if inst else None
            dest = tier(master, self.suffixes)
            known &= source is not None and dest is not None and bool(self.incidence.get(name))
            for i, multiplicity in self.incidence.get(name, {}).items():
                known &= self.valid[i]
                if i not in counts:
                    counts[i] = self.base[i].copy()
                counts[i][source] -= multiplicity
                counts[i][dest] += multiplicity
        return counts, bool(known)

    def marginal(self, name, context, target_master=None):
        counts, known = context
        inst = self.data['instances'].get(name)
        if not known or not inst or not self.incidence.get(name):
            return None
        source = tier(inst['master'], self.suffixes)
        target_master = target_master or paired_master(inst['master'], self.suffixes)
        dest = tier(target_master, self.suffixes) if target_master else None
        if source is None or dest is None or any(not self.valid[i] for i in self.incidence[name]):
            return None
        # The indexed B topology is immutable. A donor not incident to any
        # changed component has its baseline marginal, even in a large state.
        baseline_context = self.incidence[name].keys().isdisjoint(counts)
        cache_key = (name, target_master)
        if baseline_context and cache_key in self._baseline_marginals:
            return dict(self._baseline_marginals[cache_key])
        created = deleted = 0
        for i, multiplicity in self.incidence[name].items():
            old = counts.get(i, self.base[i])
            new = old.copy()
            new[source] -= multiplicity
            new[dest] += multiplicity
            b, m = self.needed(old), self.needed(new)
            created += not b and m
            deleted += b and not m
        result = dict(created=created, deleted=deleted, delta=created-deleted)
        if baseline_context:
            self._baseline_marginals[cache_key] = dict(result)
        return result

    def whole(self, assignment):
        counts, known = self.context(assignment)
        if not known:
            return None
        created = deleted = 0
        for i, new in counts.items():
            b, m = self.needed(self.base[i]), self.needed(new)
            created += not b and m
            deleted += b and not m
        return dict(created=created, deleted=deleted, delta=created-deleted)
