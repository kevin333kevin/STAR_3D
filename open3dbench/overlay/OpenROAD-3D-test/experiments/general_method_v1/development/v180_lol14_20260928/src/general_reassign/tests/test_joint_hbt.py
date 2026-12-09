import copy
import unittest

from general_reassign.hbt_repair import repair
from general_reassign.placement import physical_audit


def fixture():
    def hbt(name, xy):
        x, y = xy
        return {'name': name, 'master': 'HBT_BOTIN', 'xy': list(xy),
                'box': [x, y, x+1000, y+1000], 'orient': 'R0', 'status': 'PLACED'}
    before = {'dbu': 1000, 'die': [0, 0, 12000, 12000], 'core': [0, 0, 12000, 12000],
              'manufacturing_grid_dbu': 1,
              'instances': {}, 'masters': {'HBT_BOTIN': {'width': 1000, 'height': 1000,
                  'origin': [0, 0], 'pins': {'TOP': {'boxes': [[0, 0, 1000, 1000]]}}}},
              'nets': {}, 'hbt_pins': {}}
    return before, hbt


class JointHbtTest(unittest.TestCase):
    def test_stationary_origin_outside_query_still_blocks(self):
        before, h = fixture()
        before['instances']['fixed'] = h('fixed', [4900, 4900])
        after = copy.deepcopy(before)
        after['instances']['new'] = h('new', [6000, 6000])
        plan = {'edits': [{'old_hbts': [], 'hbt': {'name': 'new', 'xy': [6000, 6000]}}]}
        with self.assertRaisesRegex(ValueError, 'local legalization failed'):
            repair(before, after, plan, budget_um=0, max_blockers=0)

    def test_joint_assignment_and_exact_spacing(self):
        before, h = fixture()
        after = copy.deepcopy(before)
        after['instances'] = {n: h(n, [5000, 5000]) for n in ('a', 'b')}
        plan = {'edits': [{'old_hbts': [], 'hbt': {'name': n, 'xy': [5000, 5000]}} for n in ('a', 'b')]}
        result = repair(before, after, plan, budget_um=1, max_blockers=0)
        geom = {**after, 'instances': result['instances']}
        audit = physical_audit(before, geom, suffixes={'upper':'_upper','bottom':'_bottom'}, targets={},
                               displacement_cap_um=0, capacity_fraction={}, hbt_budget_um=1, hbt_records=result['hbts'])
        self.assertTrue(audit['passed'], audit['errors'])
        self.assertNotEqual(result['instances']['a']['xy'], result['instances']['b']['xy'])

    def test_local_blocker_repair_respects_fixed_B_origin(self):
        before, h = fixture()
        before['die'] = before['core'] = [0, 0, 6000, 3000]
        before['instances']['old'] = h('old', [2500, 1000])
        after = copy.deepcopy(before)
        after['instances']['new'] = h('new', [2000, 1000])
        plan = {'edits': [{'old_hbts': [], 'hbt': {'name':'new', 'xy':[2000,1000]}}]}
        with self.assertRaises(ValueError):
            repair(before, after, plan, budget_um=1, max_blockers=0)
        result = repair(before, after, plan, budget_um=1, max_blockers=1)
        self.assertEqual(result['expanded_blockers'], ['old'])
        self.assertEqual(result['hbts']['old']['anchor_xy'], [2500, 1000])
        self.assertLessEqual(result['hbts']['old']['reference_displacement_um'], 1)
        self.assertEqual(before['instances']['old']['xy'], [2500,1000])
        self.assertEqual(after['instances']['new']['xy'], [2000,1000])

    def test_budget_cannot_reset_to_search_parent(self):
        before, h = fixture()
        before['instances']['old'] = h('old', [2000,2000])
        after = copy.deepcopy(before)
        after['instances']['old'] = h('old', [10000,10000])
        plan = {'edits':[{'old_hbts':['old'], 'hbt':{'name':'old','xy':[10000,10000]}}]}
        result = repair(before, after, plan, budget_um=1)
        self.assertEqual(result['hbts']['old']['anchor_xy'], [2000,2000])
        self.assertLessEqual(result['hbts']['old']['reference_displacement_um'], 1)


if __name__ == '__main__':
    unittest.main()
