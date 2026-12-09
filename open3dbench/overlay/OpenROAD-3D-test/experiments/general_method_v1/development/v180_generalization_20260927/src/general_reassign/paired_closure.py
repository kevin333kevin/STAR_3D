"""Pure B-rooted paired whole-net closure search; no DB calls or saved seeds.

Input cells: tier, paired_tier/master, area_dbu2, paired_area_dbu2, box,
             eligible, protected/sequential/block/dont_touch/fixed flags.
Input nets: ordinary members, fixed_tiers (BTerms), B hbt_count, driver,
            supported/protected. Nets are ACTUAL HBT components, not name aliases.
cell_endpoint_masks and endpoint_debts allocate effort; never predict timing.
"""
from bisect import bisect_left
from collections import defaultdict

PRIMARY_LIMIT = 8
DONOR_LIMIT = 128
TARGET_LIMIT = 256
PROPOSAL_LIMIT = 3


def box_distance(a, b):
    return max(0, a[0]-b[2], b[0]-a[2]) + max(0, a[1]-b[3], b[1]-a[3])


class PairedClosureSearch:
    def __init__(self, cells, nets, baseline_area, capacity_limits, cell_endpoint_masks,
                 endpoint_debts, *, local_radius_dbu, observed_masks=None):
        self.cells, self.nets = cells, nets
        self.base = dict(baseline_area)
        # Match the existing nonworsening allowance for preexisting overcapacity.
        self.raw_limits = dict(capacity_limits)
        self.limits = {t:max(self.base[t], capacity_limits[t]) for t in self.base}
        if len(self.base) != 2:
            raise ValueError('two-tier input required')
        self.masks, self.debts = cell_endpoint_masks, endpoint_debts
        self.observed_masks = observed_masks or {}
        self.radius = local_radius_dbu
        self.incident = defaultdict(set)
        for key, net in nets.items():
            for n in net['members']:
                self.incident[n].add(key)
        self.eligible = {n for n,c in cells.items() if c.get('eligible')
                         and not any(c.get(k) for k in ('protected','sequential','block','dont_touch','fixed'))
                         and c.get('paired_master') and c.get('paired_tier') in self.base
                         and c.get('tier') in self.base and c['paired_tier'] != c['tier']}
        self.debt_cache = {}

    def pressure(self, names):
        mask = 0
        for n in names:
            mask |= self.masks.get(n, 0)
        if mask not in self.debt_cache:
            value, bits = 0., mask
            while bits:
                bit = bits & -bits
                value += self.debts[bit.bit_length()-1]
                bits ^= bit
            self.debt_cache[mask] = value
        return self.debt_cache[mask], mask

    def observed_pressure(self, names):
        mask = 0
        for n in names:
            mask |= self.observed_masks.get(n, 0)
        return sum(v for i,v in enumerate(self.debts) if mask & (1<<i))

    def delta_area(self, names):
        delta = {t:0 for t in self.base}
        for n in names:
            c = self.cells[n]
            delta[c['tier']] -= c['area_dbu2']
            delta[c['paired_tier']] += c['paired_area_dbu2']
        return delta

    def areas(self, names):
        return {t:self.base[t]+v for t,v in self.delta_area(names).items()}

    def capacity_ok(self, area):
        return all(area[t] <= self.limits[t] for t in self.base)

    def affected(self, names):
        return set().union(*(self.incident.get(n, set()) for n in names))

    def cut(self, names):
        """Exact required bridge COUNTS on every incident logical component.

        Unmoved loads, real gate input/output nets and fixed BTerms stay in scope.
        Direction changes on retained bridges are reported separately from count.
        Unsupported touched components have no claimed exact answer.
        """
        names = set(names)
        added = removed = retained = flips = 0
        details = {}
        for key in sorted(self.affected(names)):
            net = self.nets[key]
            if not net.get('supported', True) or net.get('protected'):
                raise ValueError('unsupported/protected affected logical component: '+key)
            tiers = set(net.get('fixed_tiers', ()))
            tiers.update(self.cells[n]['paired_tier'] if n in names else self.cells[n]['tier']
                         for n in net['members'])
            before, after = net['hbt_count'], int(len(tiers) > 1)
            if before not in (0,1) or not tiers <= set(self.base):
                raise ValueError('unmodeled bridge component: '+key)
            added += int(not before and after)
            removed += int(before and not after)
            retained += int(before and after)
            flips += int(before and after and net.get('driver') in names)
            details[key] = {'before':before, 'after':after}
        return {'added_hbts':added, 'removed_hbts':removed, 'retained_affected_hbts':retained,
                'direction_changes':flips, 'net_hbt_delta':added-removed,
                'affected_components':len(details), 'components':details}

    def closures(self):
        found = {}
        rejected = 0
        for key, net in sorted(self.nets.items()):
            if net['hbt_count'] != 1 or net.get('fixed_tiers') or net.get('protected') or not net.get('supported',True):
                continue
            for dest in sorted(self.base):
                names = frozenset(n for n in net['members'] if self.cells[n]['tier'] != dest)
                if not names or len(names)>TARGET_LIMIT or not names <= self.eligible:
                    continue
                if any(not self.nets[k].get('supported',True) or self.nets[k].get('protected') for k in self.affected(names)):
                    rejected += 1
                    continue
                # Keep full closure identities when identical maps close several nets.
                if names in found:
                    found[names]['closure_components'].append(key)
                    continue
                delta = self.delta_area(names)
                debt, mask = self.pressure(names)
                boxes = [self.cells[n]['box'] for n in names]
                found[names] = {'names':names, 'destination':dest, 'delta':delta,
                    'pressure_ns':debt, 'observed_pressure_ns':self.observed_pressure(names), 'endpoint_mask':mask, 'closure_components':[key],
                    'box':[min(b[0] for b in boxes),min(b[1] for b in boxes),
                           max(b[2] for b in boxes),max(b[3] for b in boxes)]}
        return list(found.values()), rejected

    def search(self):
        catalog, rejected = self.closures()
        primary = [c for c in catalog if (c['pressure_ns']>0 or c['observed_pressure_ns']>0)
                   and not self.capacity_ok({t:self.base[t]+c['delta'][t] for t in self.base})]
        primary.sort(key=lambda c:(-c['observed_pressure_ns'],-c['pressure_ns'],len(c['names']),tuple(sorted(c['names']))))
        primary = primary[:PRIMARY_LIMIT]
        # One index per releasing tier: no per-beam scan over ordinary cells.
        donors = {}
        for dest in self.base:
            values = [c for c in catalog if c['destination'] != dest]
            values.sort(key=lambda c:(-c['delta'][dest],tuple(sorted(c['names']))))
            donors[dest] = ([-c['delta'][dest] for c in values], values)
        rows, best = [], []
        seen_unions = set()
        for rank, p in enumerate(primary):
            dest = p['destination']
            initial = {t:self.base[t]+p['delta'][t] for t in self.base}
            required = max(0,initial[dest]-self.limits[dest])
            released, catalog_donors = donors[dest]
            start = bisect_left(released, required)
            feasible = []
            for d in catalog_donors[start:]:
                if len(p['names'])+len(d['names'])>TARGET_LIMIT or p['names'] & d['names']:
                    continue
                area = {t:initial[t]+d['delta'][t] for t in self.base}
                if self.capacity_ok(area):
                    feasible.append(d)
            # Cheap deterministic shortlist; expensive WHOLE pair cuts <=128.
            feasible.sort(key=lambda d:(box_distance(p['box'],d['box']),
                          -d['delta'][dest]-required, d['pressure_ns'],len(d['names']),tuple(sorted(d['names']))))
            shortlist = feasible[:DONOR_LIMIT]
            pc = self.cut(p['names'])
            summary = {'primary_rank':rank, 'primary_count':len(p['names']),
                       'primary_pressure_ns':p['pressure_ns'], 'primary_observed_pressure_ns':p['observed_pressure_ns'], 'primary_components':p['closure_components'],
                       'primary_areas_dbu2':initial, 'primary_cut':{k:v for k,v in pc.items() if k!='components'},
                       'capacity_feasible_donor_catalog_count':len(feasible),
                       'donor_pairs_evaluated':len(shortlist), 'spoiled_closure_pairs':0}
            pairs = []
            for d in shortlist:
                names = p['names'] | d['names']
                cut = self.cut(names)
                # Opposite halves of the same star merely swap the original cut.
                if (not any(cut['components'][k]['after']==0 for k in p['closure_components'])
                        or not any(cut['components'][k]['after']==0 for k in d['closure_components'])):
                    summary['spoiled_closure_pairs'] += 1
                    continue
                local = sum(self.cells[n]['area_dbu2'] for n in d['names']
                            if min(box_distance(self.cells[n]['box'],self.cells[m]['box']) for m in p['names']) <= self.radius)
                score = (cut['net_hbt_delta'],cut['added_hbts'],-local,d['pressure_ns'],len(names),tuple(sorted(d['names'])))
                pairs.append((score,d,names,cut,local))
            pairs.sort(key=lambda x:x[0])
            summary['closure_preserving_pairs'] = len(pairs)
            if pairs:
                _, d, names, cut, local = pairs[0]
                dc = self.cut(d['names'])
                combined_debt, _ = self.pressure(names)
                proposal = {'primary_rank':rank, 'targets':{n:self.cells[n]['paired_master'] for n in sorted(names)},
                    'target_count':len(names), 'primary_cells':sorted(p['names']), 'donor_cells':sorted(d['names']),
                    'primary_components':[k for k in p['closure_components'] if cut['components'][k]['after']==0],
                    'donor_components':[k for k in d['closure_components'] if cut['components'][k]['after']==0],
                    'primary_pressure_ns':p['pressure_ns'], 'primary_observed_pressure_ns':p['observed_pressure_ns'], 'union_coverage_debt_ns':combined_debt,
                    'donor_pressure_ns':d['pressure_ns'], 'local_released_area_dbu2':local,
                    'areas_dbu2':self.areas(names), 'capacity_passed':self.capacity_ok(self.areas(names)),
                    'primary_cut':{k:v for k,v in pc.items() if k!='components'},
                    'donor_cut':{k:v for k,v in dc.items() if k!='components'}, 'union_cut':cut,
                    'nonadditive_cut_delta':cut['net_hbt_delta']-pc['net_hbt_delta']-dc['net_hbt_delta'],
                    'coverage_is_not_timing_gain':True}
                summary['best_union_count'] = len(names)
                summary['best_union_cut_delta'] = cut['net_hbt_delta']
                if names not in seen_unions:
                    best.append(proposal)
                    seen_unions.add(names)
            rows.append(summary)
        # At most one proposal per primary; preserve high-pressure primary order.
        return {'bounds':{'primaries':PRIMARY_LIMIT,'donors_per_primary':DONOR_LIMIT,'union_targets':TARGET_LIMIT,'selected':PROPOSAL_LIMIT},
                'catalog_count':len(catalog),'model_scope_rejections':rejected,
                'baseline_area_dbu2':self.base,'raw_capacity_limits_dbu2':self.raw_limits,
                'effective_capacity_limits_dbu2':self.limits,'primary_studies':rows,
                'proposals':best[:PROPOSAL_LIMIT]}
