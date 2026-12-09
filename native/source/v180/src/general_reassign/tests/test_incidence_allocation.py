import unittest
from general_reassign.incidence_allocation import build_incidence, target_mask, mask_debt, covered_before, choose_incidence_opportunity


class IncidenceTests(unittest.TestCase):
    def test_off_path_receiver_and_HBT_alias_reach_fixed_Q(self):
        def p(n, pin): return {'kind': 'I', 'name': n, 'pin': pin}
        data = {'nets': {'a': {'pins': [p('fixed', 'Q'), p('h', 'BOT'), p('off', 'A')]},
                         'b': {'pins': [p('h', 'TOP'), p('reg', 'D')]}}}
        groups = [{'key': 'a', 'nets': ['a', 'b'], 'endpoints': [p('fixed', 'Q'), p('off', 'A'), p('reg', 'D')]}]
        path = {'endpoint': 'reg/D', 'mode': 'max', 'points': [{'pin': n} for n in ['fixed/Q', 'h/BOT', 'h/TOP', 'reg/D']]}
        index = build_incidence(data, groups, [path, path], {'reg/D': -2})
        self.assertEqual(index['missing_reported_pins'], [])
        self.assertEqual(target_mask(index, {'off': 'paired'}), 1)
        self.assertEqual(index['direct_masks'].get('off', 0), 0)
        self.assertEqual(mask_debt(target_mask(index, ['off']), index['debts']), 2)

    def test_failed_geometry_not_completed_timing_coverage(self):
        records = [{'candidate_id': 'a', 'status': 'complete', 'timing_passed': True},
                   {'candidate_id': 'b', 'status': 'failed', 'timing_passed': False}]
        self.assertEqual(covered_before(records, {'a': 1, 'b': 2}), 1)

    def test_stable_coverage_ties_and_single_opportunity_budget(self):
        nominal = {'candidate_id': 'z'}
        other = {'candidate_id': 'a'}
        self.assertEqual(choose_incidence_opportunity(nominal, [other], {'z': 1, 'a': 1}, [1], 0)[0], nominal)
        for flag in ['used', 'protected_priority']:
            self.assertEqual(choose_incidence_opportunity(nominal, [other], {'z': 1, 'a': 2}, [1, 2], 1, **{flag: True})[0], nominal)
        self.assertEqual(choose_incidence_opportunity(nominal, [other], {'z': 1, 'a': 2}, [1, 2], 1, remaining_native_attempts=0)[0], nominal)

    def test_unknown_key_is_not_rejected_and_no_pool_mutation(self):
        n = {'candidate_id': 'nominal', 'local_priority_key_ascending': [0]}
        a = {'candidate_id': 'alternative', 'local_priority_key_ascending': None}
        pool = [n, a]
        chosen, event = choose_incidence_opportunity(n, pool, {'nominal': 1, 'alternative': 2}, [1, 2], 1)
        self.assertIs(chosen, a)
        self.assertEqual(pool, [n, a])
        self.assertTrue(event['override'])
        self.assertIsNone(event['predicted_gain'])

    def test_already_novel_nominal_is_not_displaced_by_broader_candidate(self):
        nominal = {'candidate_id': 'n'}
        other = {'candidate_id': 'o'}
        chosen, event = choose_incidence_opportunity(nominal, [other], {'n': 1, 'o': 2}, [1, 10], 0)
        self.assertIs(chosen, nominal)
        self.assertFalse(event['override'])


class WorkflowPriorityTests(unittest.TestCase):
    def test_S1_hint_bypasses_incidence_and_model(self):
        from pathlib import Path
        from general_reassign.workflow import GeneralReassignWorkflow
        wf = GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
        wf.config = {'search': {}}
        desc = {'candidate_id': 'reserved', 'family': 'path_boundary'}
        pre = {'last_complement_order_event': {'hint': {'parent': 'measured'}, 'priority_applied': False}}
        wf._next_search_descriptor_policy = lambda *args: desc
        self.assertIs(wf._next_search_descriptor(Path('.'), pre, [], [], 16), desc)
        self.assertNotIn('_incidence_state', pre)

    def test_reserved_paired_preserves_electrical_window(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch
        from general_reassign.workflow import GeneralReassignWorkflow
        for slot in (1, 0):
            wf = GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
            wf.config = {'search': {'incidence_exploration': {'enabled': True},
                'electrical_rank': {'enabled': True, 'host_memory_gib': 4, 'window_size': 4}}}
            wf.resource_manager = Mock();wf.resource_manager.reserve.return_value = nullcontext()
            desc = {'candidate_id': 'paired', 'family': 'paired_closure_exchange',
                    'paired_closure_evidence': {'initial_attempt_slot': slot}}
            scorer = Mock();scorer.completed = {};scorer.score.return_value = {'local_priority_key_ascending': None}
            pre = {'_electrical_scorer': scorer, 'preflight': {'fresh_placement_metrics': {}}}
            wf._next_search_descriptor_policy = lambda *args: desc
            with TemporaryDirectory() as tmp:
                path=Path(tmp);(path/'search').mkdir()
                self.assertIs(wf._next_search_descriptor(path, pre, [], [], 16), desc)
            scorer.open_window.assert_called_once();scorer.score.assert_called_once_with(desc)
            scorer.close_window.assert_called_once()
            self.assertNotIn('_incidence_state', pre)

    def test_missing_incidence_retains_nominal_without_consuming_opportunity(self):
        from general_reassign.incidence_allocation import dispatch_incidence
        n={'candidate_id':'n'};state={};pending=[{'candidate_id':'other'}]
        chosen,event=dispatch_incidence(n,pending,[],{'missing_reported_pins':['unmapped/Q']},state,remaining_native_attempts=16)
        self.assertIs(chosen,n);self.assertEqual(state,{})
        self.assertEqual(event['reason'],'incidence_unknown');self.assertEqual(len(pending),1)

    def test_same_lane_and_untried_seed_filter(self):
        from general_reassign.incidence_allocation import dispatch_incidence
        def d(cid, cell, lane='tns', seed=None):
            return {'candidate_id': cid, 'family': 'path_boundary', 'lane': lane,
                    'capacity_seed_id': seed or cid, 'targets': {cell: 'paired'}, 'lane_score': 1}
        nominal=d('n','old'); allowed=d('allowed','new'); other_lane=d('w','big','wns'); tried=d('t','big',seed='used')
        records=[{'candidate_id':'r','descriptor':d('r','old',seed='used'),'status':'complete','timing_passed':True}]
        index={'cell_components':{'old':['a'],'new':['b'],'big':['c']},
               'component_masks':{'a':1,'b':2,'c':4},'debts':[1,2,100], 'missing_reported_pins':[]}
        pending=[allowed,other_lane,tried];state={}
        chosen,event=dispatch_incidence(nominal,pending,records,index,state,remaining_native_attempts=15)
        self.assertIs(chosen,allowed)
        self.assertEqual(event['same_untried_seed_tier_alternatives'],1)
        self.assertTrue(state['used'])
        self.assertIn(nominal,pending)
        self.assertNotIn(allowed,pending)


if __name__ == '__main__': unittest.main()
