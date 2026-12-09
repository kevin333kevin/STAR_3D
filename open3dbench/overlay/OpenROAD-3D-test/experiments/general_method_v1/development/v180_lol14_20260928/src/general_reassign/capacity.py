"""Bounded capacity compensation from current pre-route geometry."""
from __future__ import annotations

from collections import defaultdict
from math import ceil

from .inventory import is_hbt, tier
from .topology import paired_master
from .capacity_boundaries import CapacityBoundaries, topology_ties, leading_topology_ties


class CapacityCompensator:
    def __init__(self, data, *, suffixes, capacity, eligible, pressure,
                 radius_um=50, beam_width=8, branch_width=16, max_donors=16):
        self.data = data; self.suffixes = suffixes
        self.pressure = pressure; self.beam_width = beam_width
        self.branch_width = branch_width; self.max_donors = max_donors
        self.radius = int(radius_um * data['dbu'])
        self.bin_size = max(data['dbu'], self.radius // 4)
        self.grid = defaultdict(list)
        self._donor_effect_cache = {}
        self.boundaries = CapacityBoundaries(data, suffixes)
        self.base = {t:0 for t in suffixes}
        for name, inst in data['instances'].items():
            if is_hbt(inst):
                continue
            t = tier(inst['master'],suffixes)
            if t is not None:
                x0,y0,x1,y1 = inst['box'];self.base[t] += (x1-x0)*(y1-y0)
            if name in eligible and t is not None:
                x,y = inst['xy'];self.grid[(t,x//self.bin_size,y//self.bin_size)].append(name)
        x0,y0,x1,y1 = data['core'];self.core_area = (x1-x0)*(y1-y0)
        # Match the declared baseline-overrun policy; no area-match tolerance.
        self.limits = {t:max(self.base[t],self.core_area*capacity[t]) for t in suffixes}

    def totals(self, targets):
        area = dict(self.base)
        for n,m in targets.items():
            inst = self.data['instances'][n]
            t0 = tier(inst['master'],self.suffixes);t1 = tier(m,self.suffixes)
            x0,y0,x1,y1 = inst['box']; dest = self.data['masters'][m]
            area[t0] -= (x1-x0)*(y1-y0)
            area[t1] += dest['width']*dest['height']
        return area

    def excess(self, area):
        return sum(max(0,area[t]-self.limits[t]) for t in area)

    def donors(self, source_tier, seed_targets):
        anchors = [self.data['instances'][n]['xy'] for n in seed_targets]
        names = set(); span = ceil(self.radius/self.bin_size)
        for x,y in anchors:
            gx,gy = x//self.bin_size,y//self.bin_size
            for dx in range(-span,span+1):
                for dy in range(-span,span+1):
                    names.update(self.grid.get((source_tier,gx+dx,gy+dy),()))
        ranked = []
        for n in names - set(seed_targets):
            x,y = self.data['instances'][n]['xy']
            dist = min(abs(x-ax)+abs(y-ay) for ax,ay in anchors)
            if dist <= self.radius:
                ranked.append((float(self.pressure.get(n,0)),dist,n))
        return sorted(ranked)

    def _donor_effect(self, name):
        """Exact source DB-bbox relief and destination master-area cost."""
        if name not in self._donor_effect_cache:
            inst = self.data['instances'][name]
            source = tier(inst['master'], self.suffixes)
            paired = paired_master(inst['master'], self.suffixes)
            destination = tier(paired, self.suffixes)
            x0,y0,x1,y1 = inst['box']
            model = self.data['masters'][paired]
            self._donor_effect_cache[name] = (source, destination,
                (x1-x0)*(y1-y0), model['width']*model['height'])
        return self._donor_effect_cache[name]

    def _excess_reduction(self, name, area):
        source, destination, relief, cost = self._donor_effect(name)
        # Both exact tier limits enter the ranking, including any newly
        # created destination excess. No positivity filter is applied.
        if source == destination:
            return (max(0, area[source]-self.limits[source])
                    - max(0, area[source]-relief+cost-self.limits[source]))
        return (max(0, area[source]-self.limits[source])
                - max(0, area[source]-relief-self.limits[source])
                + max(0, area[destination]-self.limits[destination])
                - max(0, area[destination]+cost-self.limits[destination]))

    def _state_branches(self, pool, assignment, area):
        """Refresh from the original radius pool BEFORE bounded truncation.

        Reserve half the existing branch slots for the original pressure /
        distance order, then fill distinct slots with greatest exact excess
        reduction. The radius stays relative to the original primary bundle,
        never to selected donors. The two changes (depth and diversity) are
        one coupled bounded experiment, not a factorial causal claim.
        """
        width = self.branch_width
        if width <= 0:
            return []
        available = [row for row in pool if row[2] not in assignment]
        chosen = available[:(width+1)//2]
        names = {row[2] for row in chosen}
        # Evaluate only leading relief/pressure classes needed to fill width,
        # but examine each full tied class before truncation (including unknown).
        key = lambda row: (-self._excess_reduction(row[2], area), row[0])
        context = self.boundaries.context(assignment)
        best = leading_topology_ties(available, key,
            lambda row: (row[1], row[2]),
            lambda row: self.boundaries.marginal(row[2], context),
            lambda row: self._donor_effect(row[2]), width)
        for row in best:
            if len(chosen) >= width:
                break
            if row[2] not in names:
                chosen.append(row)
                names.add(row[2])
        return chosen

    def _area_key(self, targets):
        return tuple(sorted(self.totals(targets).items()))

    def _rank_frontier(self, states):
        return topology_ties(states,
            lambda s: (self.excess(self.totals(s[0])), s[2]),
            lambda s: (s[3], tuple(sorted(s[0]))),
            lambda s: self.boundaries.whole(s[0]),
            lambda s: self._area_key(s[0]))

    def _rank_solutions(self, solutions):
        return topology_ties(solutions,
            lambda s: (len(s['donors']), s['pressure_cost']),
            lambda s: (s['donor_distance_dbu'], tuple(sorted(s['targets']))),
            lambda s: self.boundaries.whole(s['targets']),
            lambda s: self._area_key(s['targets']))

    def propose(self, targets, *, excluded_donors=()):
        initial = self.totals(targets)
        if self.excess(initial) <= 0:
            return {'status':'already_within_capacity','proposals':[],'states':0}
        excluded = set(excluded_donors)
        pools = {t:[row for row in self.donors(t,targets) if row[2] not in excluded]
                 for t in self.suffixes}
        frontier = [(dict(targets),(),0.0,0)]; solutions = [];seen = set(); states = 0
        for depth in range(self.max_donors):
            next_frontier = []
            for assignment, donors, pressure_cost, travel in frontier:
                area = self.totals(assignment)
                source = max(area,key=lambda t:area[t]-self.limits[t])
                for pressure,dist,n in self._state_branches(pools[source], assignment, area):
                    if n in assignment:
                        continue
                    updated = {**assignment,n:paired_master(self.data['instances'][n]['master'],self.suffixes)}
                    key = tuple(sorted(updated.items()))
                    if key in seen:
                        continue
                    seen.add(key);states += 1
                    new_area = self.totals(updated)
                    state = (updated,donors+(n,),pressure_cost+pressure,travel+dist)
                    if self.excess(new_area) <= 0:
                        solutions.append({'targets':updated,'donors':list(state[1]),'areas_dbu2':new_area,
                                          'pressure_cost':state[2],'donor_distance_dbu':state[3]})
                    else:
                        next_frontier.append(state)
            if solutions:
                break
            next_frontier = self._rank_frontier(next_frontier)
            frontier = next_frontier[:self.beam_width]
            if not frontier:
                break
        solutions = self._rank_solutions(solutions)
        return {'status':'capacity_compensated' if solutions else 'bounded_search_exhausted',
                'proposals':solutions[:self.beam_width],'states':states,
                'initial_areas_dbu2':initial,'capacity_limits_dbu2':self.limits,
                'requires':['complete topology transaction','ordinary and HBT legalization','full fresh setup/hold STA'],
                'pressure_is_not_predicted_gain':True}
