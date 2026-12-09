import unittest

from general_reassign.capacity import CapacityCompensator
from general_reassign.search_policy import expand_capacity_descriptors


def fixture():
    data = {'dbu': 1, 'core': [0, 0, 100, 100], 'instances': {}, 'nets': {}, 'hbt_pins': {},
            'masters': {m: {'width': 10, 'height': 1} for m in ('X_upper', 'X_bottom')}}
    for i, (name, tier) in enumerate([('seed', 'bottom'), ('retained', 'upper'), ('outside', 'upper')]):
        data['instances'][name] = {'master': 'X_'+tier, 'xy': [i, 0], 'box': [i, 0, i+10, 1]}
    entry = {'tier_master_suffixes': {'upper': '_upper', 'bottom': '_bottom'},
             'constraints': {'tier_capacity': {'upper': .002, 'bottom': .002},
                             'ordinary_max_displacement_um': 50}}
    return data, entry


class PathPartitionCapacityTests(unittest.TestCase):
    def test_retained_only_donor_cannot_satisfy_capacity_by_breaking_partition(self):
        data, entry = fixture()
        solver = CapacityCompensator(data, suffixes=entry['tier_master_suffixes'],
            capacity=entry['constraints']['tier_capacity'], eligible={'seed', 'retained'},
            pressure={}, radius_um=50)
        result = solver.propose({'seed': 'X_upper'}, excluded_donors={'retained'})
        self.assertEqual(result['status'], 'bounded_search_exhausted')
        self.assertEqual(result['proposals'], [])

    def test_exclusion_is_per_seed_and_not_a_global_eligibility_mutation(self):
        data, entry = fixture()
        solver = CapacityCompensator(data, suffixes=entry['tier_master_suffixes'],
            capacity=entry['constraints']['tier_capacity'], eligible=set(data['instances']),
            pressure={}, radius_um=50)
        targets = {'seed': 'X_upper'}
        original = solver.propose(targets)
        self.assertIn('retained', original['proposals'][0]['donors'])
        limited = solver.propose(targets, excluded_donors={'retained'})
        self.assertTrue(limited['proposals'])
        self.assertTrue(all(p['donors'] == ['outside'] for p in limited['proposals']))
        self.assertEqual(solver.propose(targets), original)

    def test_expansion_preserves_declared_retained_stage_tier(self):
        data, entry = fixture()
        seed = {'candidate_id': 'partition', 'family': 'path_partition', 'targets': {'seed': 'X_upper'},
                'rationale': 'partition', 'path_partition_evidence': {'segment_cells': ['seed', 'retained']}}
        output = expand_capacity_descriptors(data,
            {'descriptors': [seed], 'eligible_cells': list(data['instances'])}, {'max': {}},
            entry=entry, options={'beam_width': 8, 'branch_width': 16, 'max_donors': 4, 'variants_per_seed': 4}, cap=64)
        self.assertTrue(output['descriptors'])
        for row in output['descriptors']:
            self.assertEqual(row['targets'], {'seed': 'X_upper', 'outside': 'X_bottom'})
        self.assertEqual(output['capacity_expansion']['seeds'][0]['retained_path_stages_excluded_from_donors'], ['retained'])


if __name__ == '__main__':
    unittest.main()
