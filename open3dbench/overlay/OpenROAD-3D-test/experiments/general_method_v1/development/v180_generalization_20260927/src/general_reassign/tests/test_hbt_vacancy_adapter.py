"""Tiny real-phase adapter tests against the new main copy only."""
import copy
import unittest

from general_reassign.hbt_vacancy_adapter import repair

LIMITS = dict(max_chain_depth=8, owner_visits_per_demand=1024,
              total_owner_visits=16384, max_extra_slots=0)


def master(direction):
    return dict(width=10, height=10, origin=[0, 0], pin_geometry_complete=True,
                pins={'BOT': {'io': direction, 'boxes': [[0, 0, 10, 10]]},
                      'TOP': {'io': 'OUTPUT' if direction == 'INPUT' else 'INPUT',
                              'boxes': [[0, 0, 10, 10]]}})


def inst(name, x, model='HBT_BOTIN'):
    return dict(name=name, master=model, xy=[x, 20], box=[x, 20, x+10, 30],
                orient='R0', status='PLACED', dont_touch=False, module='top')


def fixture():
    before = dict(dbu=10, manufacturing_grid_dbu=2, die=[-20, 0, 100, 60],
                  masters={'HBT_BOTIN': master('INPUT'), 'HBT_TOPIN': master('OUTPUT')},
                  instances={n: inst(n, x) for n, x in [('a', 20), ('b', 40), ('deleted', 60)]})
    after = copy.deepcopy(before)
    del after['instances']['deleted']
    after['instances']['new'] = inst('new', 0)
    plan = {'edits': [{'old_hbts': ['deleted'],
                       'hbt': {'name': 'new', 'master': 'HBT_BOTIN', 'xy': [0, 20]}}]}
    return before, after, plan


def run(before, after, plan, **kw):
    return repair(before, after, plan, limits=LIMITS, budget_um=2, **kw)


class AdapterIntegrationTests(unittest.TestCase):
    def test_actual_grid_return_success(self):
        b, a, p = fixture()
        r = run(b, a, p)
        self.assertEqual(r['status'], 'assigned')
        self.assertEqual(r['grid_step_dbu'], 2)
        self.assertNotEqual(r['grid_step_dbu'], b['dbu'])
        for xy in r['placements'].values():
            self.assertEqual([v % 2 for v in xy], [0, 0])

    def test_actual_grid_return_noop(self):
        b, _, _ = fixture(); a = copy.deepcopy(b)
        r = run(b, a, {'edits': []})
        self.assertEqual(r['status'], 'assigned')
        self.assertEqual(r['grid_step_dbu'], 2)
        self.assertEqual(r['hbts'], {})
        self.assertEqual(r['repair_scope'], [])
        self.assertEqual(r['instances'], a['instances'])

    def test_bounded_failure_has_no_submit_geometry(self):
        b, a, p = fixture(); original = copy.deepcopy((b, a, p))
        r = run(b, a, p, protected_hbts={'b'})
        self.assertEqual(r['status'], 'bounded_no_vacancy_chain')
        for field in ('instances', 'placements', 'hbts', 'assignment'):
            self.assertNotIn(field, r)
        self.assertEqual((b, a, p), original)
        self.assertTrue(r['traces'][-1]['not_global_infeasibility'])

    def test_protected_deletion_rejected(self):
        b, a, p = fixture()
        with self.assertRaises(ValueError):
            run(b, a, p, protected_hbts={'deleted'})

    def test_protected_retained_affected_rejected(self):
        b, _, _ = fixture(); a = copy.deepcopy(b)
        p = {'edits': [{'old_hbts': ['a'], 'hbt': {'name': 'a', 'xy': [20, 20]}}]}
        with self.assertRaises(ValueError):
            run(b, a, p, protected_hbts={'a'})

    def test_affected_fixed_and_dont_touch_rejected(self):
        for status, dont_touch in [('LOCKED', False), ('FIRM', False), ('COVER', False), ('PLACED', True)]:
            with self.subTest(status=status, dont_touch=dont_touch):
                b, _, _ = fixture(); a = copy.deepcopy(b)
                a['instances']['a'].update(status=status, dont_touch=dont_touch)
                p = {'edits': [{'old_hbts': ['a'], 'hbt': {'name': 'a', 'xy': [20, 20]}}]}
                with self.assertRaises(ValueError): run(b, a, p)

    def test_success_scope_blockers_B_and_FIRST_records(self):
        b, a, p = fixture(); original = copy.deepcopy((b, a, p))
        r = run(b, a, p)
        self.assertEqual(r['placements'], {'a': [40, 20], 'b': [60, 20], 'new': [20, 20]})
        self.assertEqual(set(r['repair_scope']), {'a', 'b', 'new'})
        self.assertEqual(set(r['hbts']), set(r['repair_scope']))
        self.assertEqual(set(r['old_hbt_movers']), {'a', 'b'})
        self.assertEqual(set(r['expanded_blockers']), {'a', 'b'})
        for name, record in r['hbts'].items():
            reference = b['instances'][name]['xy'] if name in b['instances'] else [0, 20]
            self.assertEqual(record['anchor_xy'], reference)
            self.assertEqual(record['before_xy'], a['instances'][name]['xy'])
            self.assertEqual(record['after_xy'], r['placements'][name])
            self.assertEqual(record['reference_displacement_um'], 2)
            self.assertEqual(record['budget_um'], 2)
            self.assertEqual(record['role'], 'topology_affected' if name == 'new' else 'local_blocker')
            self.assertEqual(record['reference'], 'original_algorithmic_anchor' if name == 'new' else 'fixed_B_origin')
        self.assertEqual((b, a, p), original)

    def test_retained_direction_replacement_real_master_phase(self):
        b, _, _ = fixture(); a = copy.deepcopy(b)
        a['instances']['a']['master'] = 'HBT_TOPIN'
        p = {'edits': [{'old_hbts': ['a'], 'hbt': {'name': 'a', 'xy': [20, 20], 'master': 'HBT_TOPIN'}}]}
        r = run(b, a, p)
        self.assertEqual(r['status'], 'assigned')
        self.assertEqual(r['instances']['a']['master'], 'HBT_TOPIN')
        self.assertEqual(r['hbts']['a']['anchor_xy'], b['instances']['a']['xy'])
        self.assertEqual(r['grid_step_dbu'], 2)


if __name__ == '__main__': unittest.main()
