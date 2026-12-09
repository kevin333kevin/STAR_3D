import copy
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from general_reassign import hbt_grid as grid
from general_reassign import hbt_point_domains as domains
from general_reassign import hbt_point_assignment as assignment
from general_reassign.electrical import geometry_inputs as geometry


def mobile(anchor, *, step=10, rx=0, ry=0, size=(10, 10)):
    return {'anchor': list(anchor), 'size': list(size),
            'origin_grid': {'step': step, 'x_residue': rx, 'y_residue': ry}}


class GridTests(unittest.TestCase):
    def test_bbox_origin_all_orientations_and_nonzero_master_origin(self):
        master = {'width': 37, 'height': 23, 'origin': [3, 7],
                  'pins': {'P': {'boxes': [[2, 4, 12, 14]]}}}
        expected = {'R0': (5, 9), 'MX': (5, 8), 'MY': (8, 9), 'R180': (8, 8),
                    'R90': (8, 5), 'R270': (9, 8), 'MXR90': (9, 5), 'MYR90': (8, 8)}
        for orient, phase in expected.items():
            with self.subTest(orient=orient):
                value = grid.legal_origin_phases(master, orient, 10)
                self.assertEqual(value['status'], 'supported')
                self.assertEqual((value['origin_grid']['x_residue'], value['origin_grid']['y_residue']), phase)
                rotated = orient in ('R90', 'R270', 'MXR90', 'MYR90')
                self.assertEqual(value['oriented_size'], [23, 37] if rotated else [37, 23])
                rect = value['transformed_pin_rectangles'][0]['box']
                world = [rect[0]+phase[0], rect[1]+phase[1], rect[2]+phase[0], rect[3]+phase[1]]
                self.assertTrue(all(v % 10 == 0 for v in world))
                self.assertEqual(geometry.placed_pin_xy(master, 'P', phase, orient),
                                 [(world[0]+world[2])//2, (world[1]+world[3])//2])

    def test_missing_and_incompatible_all_pin_geometry(self):
        master = {'width': 20, 'height': 20, 'origin': [0, 0],
                  'pins': {'A': {'boxes': [[0, 0, 10, 10]]}, 'B': {'boxes': [[1, 0, 11, 10]]}}}
        self.assertEqual(grid.legal_origin_phases(master, 'R0', 10)['status'], 'unsupported')
        master['pins']['B']['boxes'] = []
        self.assertEqual(grid.legal_origin_phases(master, 'R0', 10)['status'], 'unknown')
        self.assertEqual(grid.legal_origin_phases({}, 'R0', 10)['status'], 'unknown')
        r = mobile([0, 0]); del r['origin_grid']
        value = domains.generate_point_domains({'a': r}, {}, [0, 0, 100, 100], spacing=1, margin=0, budget=10)
        self.assertEqual(value['status'], 'unsupported')

    def test_inward_rebuild_rescues_plus_minus_one_slab(self):
        # Old nearest/corners on ±1 slab boundaries contain no grid point.
        old_sample = {(1, 1), (1, 19), (19, 1), (19, 19)}
        self.assertFalse(any(x % 10 == y % 10 == 0 for x, y in old_sample))
        points = domains.region_points([1, 1, 19, 19], [1, 1], 18, (10, 0, 0))
        self.assertEqual(points, [(10, 10)])

    def test_nonzero_residue_contacts_are_rebuilt_inward(self):
        points = domains.region_points([-9, -9, 26, 26], [-3, -3], 60, (10, 3, 7), [14], [18])
        self.assertEqual(points[0], (-7, -3))
        self.assertTrue(all((x-3) % 10 == (y-7) % 10 == 0 for x, y in points))
        self.assertIn((13, 17), points)
        self.assertIn((23, 17), points)

    def test_different_grid_and_residues_per_mobile(self):
        records = {'a': mobile([20, 20]), 'b': mobile([25, 27], step=20, rx=5, ry=7)}
        result = domains.generate_point_domains(records, {}, [0, 0, 100, 100],
            spacing=1, margin=0, budget=30)
        self.assertEqual(result['status'], 'ok')
        for name, points in result['domains'].items():
            self.assertIn(tuple(records[name]['anchor']), points)
            self.assertTrue(all(grid.on_grid(p, records[name]) for p in points))

    def test_original_L1_exact_ten_um_and_offphase_anchor_not_reset(self):
        self.assertEqual(domains.region_points([20000, 0, 20009, 0], [0, 0], 20000, (10, 0, 0)), [(20000, 0)])
        self.assertEqual(domains.region_points([20001, 0, 20019, 0], [0, 0], 20000, (10, 0, 0)), [])
        self.assertEqual(domains.region_points([0, 0, 10, 10], [1, 1], 1, (10, 0, 0)), [])
        diamond = domains.region_points([-30, -30, 30, 30], [0, 0], 20, (10, 0, 0))
        self.assertIn((20, 0), diamond)
        self.assertTrue(all(abs(x)+abs(y) <= 20 for x, y in diamond))

    def test_after_round_collision_and_domain_rebuild_alternative(self):
        fixed = {'f': [17, 0, 27, 10]}
        self.assertFalse(assignment.overlaps([6, 0, 16, 10], fixed['f'], 1))
        self.assertTrue(assignment.overlaps([10, 0, 20, 10], fixed['f'], 1))
        records = {'a': mobile([6, 0])}; before = copy.deepcopy(records)
        result = domains.generate_point_domains(records, fixed, [-20, 0, 40, 10], spacing=1, margin=0, budget=6)
        self.assertEqual(result['domains']['a'], [(0, 0)])
        self.assertEqual(records, before)

    def test_region_diversity_cap_and_far_region_survive(self):
        records = {'a': mobile([0, 0])}
        with patch.object(domains, 'free_regions', return_value=[[0, 0, 20, 20], [100, 0, 120, 20]]):
            result = domains.generate_point_domains(records, {}, [0, 0, 200, 200], spacing=1, margin=0,
                budget=200, point_limit=2, region_diversity=True)
        self.assertEqual(result['domains']['a'], [(0, 0), (100, 0)])
        # Several overlapping domain views provide >128 distinct projected
        # contacts; truncation is still after per-region legal regeneration.
        rectangles = [[i*10, 0, i*10+200, 200] for i in range(30)]
        with patch.object(domains, 'free_regions', return_value=rectangles):
            result = domains.generate_point_domains(records, {}, [0, 0, 600, 600], spacing=1, margin=0,
                budget=1000, point_limit=128, region_diversity=True)
        self.assertEqual(len(result['domains']['a']), 128)
        self.assertTrue(all(grid.on_grid(p, records['a']) for p in result['domains']['a']))

    def test_two_tiny_solver_cases_grid_spacing_original_cap_and_blocker_limit(self):
        records = {'a': mobile([6, 0]), 'blocker': mobile([-10, 0])}
        fixed = {'f': [17, 0, 27, 10]}; before = copy.deepcopy(records)
        result = assignment.solve_points(records, fixed, [-20, 0, 40, 10], spacing=1, margin=0,
            budget=10, optional=['blocker'], max_blockers=8, point_limit=128,
            region_diversity=True, minimize_blockers=True, time_limit=2)
        self.assertEqual(result['status'], 'feasible')
        self.assertEqual(result['placements'], {'a': [0, 0], 'blocker': [-20, 0]})
        self.assertEqual(result['geometry_errors'], [])
        self.assertEqual(result['moved_optional'], ['blocker'])
        self.assertEqual(records, before)
        denied = assignment.solve_points(records, fixed, [-20, 0, 40, 10], spacing=1, margin=0,
            budget=10, optional=['blocker'], max_blockers=0, point_limit=128,
            region_diversity=True, minimize_blockers=True, time_limit=2)
        self.assertEqual(denied['status'], 'infeasible_in_sample')


if __name__ == '__main__': unittest.main()
