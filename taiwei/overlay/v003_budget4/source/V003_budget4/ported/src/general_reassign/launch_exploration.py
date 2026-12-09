"""One current-B direct-load exploration, replacing the incidence opportunity.

The optional hint only reorders existing complete maps in the selected S0 tier.
Unknown features leave the ordinary dispatcher available. No timing prediction.
"""
from collections import Counter
from pathlib import Path

from .capacity import CapacityCompensator
from .inventory import component_groups, tier
from .topology import paired_master
from .propose import read_endpoint_slacks
from .electrical.geometry_inputs import read_path_observations
from .shared_libraries import libraries_for
from .electrical.ranking import mechanism


class DirectLaunchExplorer:
    def __init__(self, preflight, entry, options):
        from .launch_cap import LaunchBoundaries
        self.data = data = preflight['data']
        self.suffixes = entry['tier_master_suffixes']
        self.eligible = set(preflight['descriptors']['eligible_cells'])
        self.capacity = CapacityCompensator(data, suffixes=self.suffixes,
            capacity=entry['constraints']['tier_capacity'], eligible=(), pressure={})
        scorer = preflight.get('_electrical_scorer')
        if scorer is not None and scorer.ready:
            libraries, paths, slacks = scorer.libraries, scorer.paths, scorer.slacks
        else:
            libraries = libraries_for(preflight)
            placement = Path(preflight['placement_dir'])
            paths = read_path_observations(placement/'setup_paths.rpt')
            slacks = read_endpoint_slacks(placement/'endpoints.tsv')['max']
        hbt_masters = entry['constraints']['hbt']['masters']
        self.index = LaunchBoundaries(data, component_groups(data, hbt_masters=hbt_masters),
            paths, slacks, libraries, self.suffixes, tier, hbt_masters)
        self.features = {}
        self.max_feature_maps = int(options['max_feature_maps'])

    def valid(self, descriptor):
        targets = descriptor['targets']
        if not targets or any(n not in self.eligible or n not in self.data['instances']
                or m not in self.data['masters']
                or m != paired_master(self.data['instances'][n]['master'], self.suffixes)
                for n, m in targets.items()):
            return False
        return self.capacity.excess(self.capacity.totals(targets)) <= 0

    def measure(self, descriptor):
        cid = descriptor['candidate_id']
        if cid not in self.features:
            if len(self.features) >= self.max_feature_maps:
                return None
            self.features[cid] = self.index.measure(descriptor['targets'])
        return self.features[cid]


def dispatch_launch(nominal, pending, records, explorer, state, *, remaining_native_attempts):
    from .launch_cap import nominate
    if state.get('used') or remaining_native_attempts <= 0:
        return nominal, {'override': False, 'reason': 'opportunity_or_budget_consumed'}
    if explorer.index.unknown:
        return nominal, {'override': False, 'reason': 'launch_boundary_unknown',
                         'unknown_boundaries': explorer.index.unknown}
    seeds = {r['descriptor'].get('capacity_seed_id', r['candidate_id']) for r in records}
    if nominal.get('capacity_seed_id', nominal['candidate_id']) in seeds:
        return nominal, {'override': False, 'reason': 'preserve_measured_seed_priority'}
    attempt = len(records) + 1
    group = (mechanism(nominal), nominal.get('lane', 'wns'))
    alternatives = sorted((d for d in pending
        if (mechanism(d), d.get('lane', 'wns')) == group
        and d.get('capacity_seed_id', d['candidate_id']) not in seeds
        and d.get('paired_closure_evidence', {}).get('initial_attempt_slot', 0) <= attempt),
        key=lambda d: (-d.get('lane_score', 0), d['candidate_id']))
    attempted_maps = {tuple(sorted(r['descriptor']['targets'].items())) for r in records}
    complete = [r for r in records if r.get('status') == 'complete' and r.get('timing_passed')]
    for r in complete:
        explorer.measure(r['descriptor'])
    choices, rejected = [], Counter()
    for d in [nominal] + alternatives:
        if tuple(sorted(d['targets'].items())) in attempted_maps:
            rejected['already_attempted_map'] += 1
        elif not explorer.valid(d):
            rejected['ineligible_or_capacity_excess'] += 1
        else:
            if explorer.measure(d) is None:
                rejected['feature_budget_exhausted'] += 1
            else:
                choices.append(d)
    chosen, event = nominate(explorer.features, choices, complete, nominal)
    event.update(attempt=attempt, nominal_candidate_id=nominal['candidate_id'],
        selected_candidate_id=chosen['candidate_id'], mechanism=group[0], lane=group[1],
        same_untried_seed_tier_alternatives=len(alternatives),
        optional_nomination_rejections=dict(rejected), eligible_choices=len(choices),
        native_budget_changed=False, timing_gain_prediction=None,
        wire_RC_included=False, complete_target_map_used=True)
    event['cached_feature_maps'] = len(explorer.features)
    if event['override']:
        event['selected_direct_cap_features'] = explorer.features[chosen['candidate_id']]
        event['nominal_direct_cap_features'] = explorer.features.get(nominal['candidate_id'])
        event['model_window_skipped'] = True
        pending.remove(chosen)
        pending.append(nominal)
        state.update(used=True, candidate_id=chosen['candidate_id'], attempt=attempt)
    return chosen, event
