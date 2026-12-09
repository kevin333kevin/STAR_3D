import unittest

from general_reassign.bulk_core import BulkFrontierSearch, CoverageIndex


class BulkPassTests(unittest.TestCase):
    def solver(self):
        cells = {'c'+str(i): {'master':'X_bottom', 'paired_master':'X_upper',
                    'tier':'bottom', 'paired_tier':'upper', 'width_dbu':1, 'height_dbu':1,
                    'paired_width_dbu':1, 'paired_height_dbu':1, 'xy':(i,0)} for i in range(9)}
        index = CoverageIndex([{'endpoint':'e', 'slack':-.1}], {'e':list(cells)}, movable=cells)
        return BulkFrontierSearch(index, cells, {'X_bottom':'X_upper'},
            adjacency={n:set(cells)-{n} for n in cells}, baseline_area={'bottom':9,'upper':0},
            capacity_limits={'bottom':100,'upper':100}, max_bundle_cells=8,
            prefix_sizes=[4,8], max_fm_steps=16, max_pool_cells=16)

    def test_negative_additions_can_reach_a_large_joint_prefix_without_immediate_undo(self):
        solver = self.solver()
        states = solver.fm_pass(['c0'], [0], 'tns')
        self.assertEqual(max(len(s['targets']) for s in states), 8)
        self.assertTrue(any(s['proxy_score'] < 0 for s in states))
        for previous, current in zip(states, states[1:]):
            self.assertTrue(set(previous['targets']) < set(current['targets']))

    def test_lns_can_remove_a_nonanchor_parent_move_but_not_readd_it_in_the_same_pass(self):
        solver = self.solver()
        states = solver.fm_pass(['c0'], [0], 'tns', initial_targets=['c0','c1'])
        self.assertIn('c1', states[0]['targets'])
        self.assertNotIn('c1', states[1]['targets'])
        self.assertTrue(all('c0' in s['targets'] and 'c1' not in s['targets'] for s in states[1:]))

    def test_native_path_support_precedes_unmeasured_graph_pressure_for_seed_choice(self):
        solver = self.solver()
        solver.cells['c0']['timing_supported'] = True
        solver.index.cell_pressure['c1'] = 1000
        self.assertEqual(solver._seed_cells(0)[0], 'c0')


if __name__ == '__main__':
    unittest.main()
