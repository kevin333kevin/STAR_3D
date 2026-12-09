import copy
import unittest

from general_reassign.hbt_repair import repair
from general_reassign.hbt_phase_constraints import instance_grids, phase_errors
from general_reassign.tests.test_joint_hbt import fixture


class PhaseIntegrationTests(unittest.TestCase):
    def test_joint_sampler_rebuilds_phase_points_with_original_L1_limit(self):
        before, h = fixture(); before['manufacturing_grid_dbu'] = 10
        after = copy.deepcopy(before); after['instances']['new'] = h('new', [5001, 5000])
        plan = {'edits': [{'old_hbts': [], 'hbt': {'name': 'new', 'xy': [5001, 5000]}}]}
        result = repair(before, after, plan, budget_um=.001, max_blockers=0)
        self.assertEqual(result['instances']['new']['xy'], [5000, 5000])
        self.assertEqual(result['hbts']['new']['anchor_xy'], [5001, 5000])
        self.assertEqual(result['hbts']['new']['reference_displacement_um'], .001)
        with self.assertRaises(ValueError):
            repair(before, after, plan, budget_um=0, max_blockers=0)

    def test_readback_detects_off_phase_xy(self):
        before, h = fixture(); before['manufacturing_grid_dbu'] = 10
        after = copy.deepcopy(before); after['instances']['new'] = h('new', [5000, 5000])
        self.assertEqual(phase_errors(before, after), [])
        after['instances']['new']['xy'][0] += 1
        self.assertEqual(len(phase_errors(before, after)), 1)

    def test_required_technology_is_not_invented(self):
        before, h = fixture(); del before['manufacturing_grid_dbu']
        with self.assertRaisesRegex(ValueError, 'missing actual B'):
            instance_grids(before, {'new': h('new', [5000, 5000])}, required=True)


if __name__ == '__main__':
    unittest.main()
