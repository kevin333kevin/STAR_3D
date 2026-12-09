"""Real tiny adapter geometry; no external jobs or point solver."""
import copy
import unittest
from unittest.mock import patch
from .test_hbt_vacancy_adapter import fixture, LIMITS
from general_reassign import hbt_repair_dispatch as dispatch

CONFIG = {'enabled': True, 'limits': LIMITS}


class DispatchIntegrationTests(unittest.TestCase):
    def test_actual_joint_success_bypasses_vacancy(self):
        b, a, p = fixture(); original = copy.deepcopy((b, a, p))
        with patch.object(dispatch, 'vacancy_repair') as vacancy:
            r = dispatch.repair(b, a, p, vacancy_chain=CONFIG, budget_um=2,
                                max_blockers=0, node_budget=100, scope_budget=1,
                                point_fallback=None)
        vacancy.assert_not_called()
        self.assertIn('new', r['hbts'])
        self.assertEqual((b, a, p), original)
        self.assertNotIn('prior_joint_failure', r)

    def test_actual_failed_joint_falls_back_with_original_inputs(self):
        b, a, p = fixture(); original = copy.deepcopy((b, a, p))
        actual_vacancy = dispatch.vacancy_repair
        seen = []
        def observe(vb, va, vp, **kw):
            self.assertIs(vb, b); self.assertIs(va, a); self.assertIs(vp, p)
            self.assertEqual((vb, va, vp), original)
            seen.append(True)
            return actual_vacancy(vb, va, vp, **kw)
        with patch.object(dispatch, 'vacancy_repair', side_effect=observe):
            r = dispatch.repair(b, a, p, vacancy_chain=CONFIG, budget_um=2,
                                max_blockers=0, node_budget=0, scope_budget=1,
                                point_fallback=None)
        self.assertEqual(seen, [True])
        self.assertEqual(r['status'], 'assigned')
        self.assertTrue(r['prior_joint_failure'])
        self.assertEqual(r['placements'], {'a': [40, 20], 'b': [60, 20], 'new': [20, 20]})
        self.assertEqual(r['hbts']['new']['anchor_xy'], [0, 20])
        self.assertEqual((b, a, p), original)

    def test_bounded_exception_keeps_joint_and_vacancy_details(self):
        b, a, p = fixture(); original = copy.deepcopy((b, a, p))
        joint_error = ValueError('bounded joint fixture')
        joint_error.point_repair_details = {'status': 'infeasible_in_sample', 'nodes': 0}
        with patch.object(dispatch, 'joint_repair', side_effect=joint_error):
            with self.assertRaises(dispatch.BoundedVacancyFailure) as caught:
                dispatch.repair(b, a, p, vacancy_chain=CONFIG, budget_um=2,
                                protected_hbts={'b'})
        error = caught.exception
        self.assertEqual(error.joint_repair_failure, str(joint_error))
        self.assertEqual(error.point_repair_details, joint_error.point_repair_details)
        self.assertIs(error.__cause__, joint_error)
        details = error.vacancy_repair_details
        self.assertEqual(details['status'], 'bounded_no_vacancy_chain')
        self.assertTrue(details['traces'][-1]['not_global_infeasibility'])
        self.assertNotIn('instances', details); self.assertNotIn('placements', details)
        self.assertEqual((b, a, p), original)

    def test_disabled_feature_preserves_joint_failure_without_fallback(self):
        b, a, p = fixture(); error = ValueError('joint only')
        with patch.object(dispatch, 'joint_repair', side_effect=error), patch.object(dispatch, 'vacancy_repair') as vacancy:
            with self.assertRaises(ValueError) as caught:
                dispatch.repair(b, a, p, vacancy_chain={'enabled': False})
        self.assertIs(caught.exception, error)
        vacancy.assert_not_called()


if __name__ == '__main__': unittest.main()
