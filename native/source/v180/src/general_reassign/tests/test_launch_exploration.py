import json
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from general_reassign.launch_exploration import DirectLaunchExplorer, dispatch_launch


def desc(cid, lane='tns', seed=None):
    return {'candidate_id': cid, 'family': 'path_boundary', 'lane': lane,
            'capacity_seed_id': seed or cid, 'targets': {cid: 'C_upper'}, 'lane_score': 1}


class DispatchTests(unittest.TestCase):
    def test_same_tier_complete_maps_and_once_even_after_geometry_failure(self):
        n, a, w, tried, invalid = desc('n'), desc('a'), desc('w', 'wns'), desc('t', seed='used'), desc('bad')
        records = [{'candidate_id': 'r', 'descriptor': desc('r', seed='used'),
                    'status': 'failed', 'timing_passed': False}]
        explorer = SimpleNamespace(index=SimpleNamespace(unknown=[]), features={},
            valid=lambda d: d is not invalid, measure=lambda d: {})
        explorer.features = {d['candidate_id']: {} for d in [n, a]}
        pending, state = [a, w, tried, invalid], {}
        def nominate(features, choices, complete, nominal):
            self.assertEqual(choices, [n, a]); self.assertEqual(complete, [])
            return a, {'override': True}
        with patch('general_reassign.launch_cap.nominate', side_effect=nominate) as picker:
            chosen, event = dispatch_launch(n, pending, records, explorer, state, remaining_native_attempts=15)
            self.assertIs(chosen, a); self.assertIn(n, pending); self.assertNotIn(a, pending)
            self.assertTrue(event['model_window_skipped'])
            self.assertEqual(event['optional_nomination_rejections']['ineligible_or_capacity_excess'], 1)
            # The persisted opportunity stays consumed even if selected geometry fails.
            restored = json.loads(json.dumps(state))
            chosen, event = dispatch_launch(n, pending, records, explorer, restored, remaining_native_attempts=14)
            self.assertIs(chosen, n); picker.assert_called_once()

    def test_unknown_optional_direction_leaves_pool_and_budget(self):
        n, a = desc('n'), desc('a'); pending = [a]; state = {}
        explorer = SimpleNamespace(index=SimpleNamespace(unknown=[{'pin': 'Q'}]))
        chosen, event = dispatch_launch(n, pending, [], explorer, state, remaining_native_attempts=16)
        self.assertIs(chosen, n); self.assertEqual(pending, [a]); self.assertFalse(state)
        self.assertFalse(event['override'])

    def test_capacity_compensating_donor_is_part_of_map(self):
        from general_reassign.capacity import CapacityCompensator
        e = DirectLaunchExplorer.__new__(DirectLaunchExplorer)
        e.suffixes = {'bottom': '_bottom', 'upper': '_upper'}
        e.data = {'dbu': 1, 'core': [0, 0, 10, 1], 'instances': {
            'a': {'master': 'C_bottom', 'xy': [0, 0], 'box': [0, 0, 6, 1]},
            'b': {'master': 'C_upper', 'xy': [0, 0], 'box': [0, 0, 6, 1]}},
            'masters': {m: {'width': 6, 'height': 1} for m in ['C_bottom', 'C_upper']}}
        e.eligible = {'a', 'b'}
        e.capacity = CapacityCompensator(e.data, suffixes=e.suffixes,
            capacity={'bottom': .6, 'upper': .6}, eligible=(), pressure={})
        self.assertFalse(e.valid({'targets': {'a': 'C_upper'}}))
        self.assertTrue(e.valid({'targets': {'a': 'C_upper', 'b': 'C_bottom'}}))
        e.eligible.remove('b')
        self.assertFalse(e.valid({'targets': {'a': 'C_upper', 'b': 'C_bottom'}}))


class WorkflowTests(unittest.TestCase):
    def test_persistent_override_and_priority_guards(self):
        from general_reassign.workflow import GeneralReassignWorkflow
        for guard in ('none', 'paired', 'S1', 'used'):
            with self.subTest(guard=guard), TemporaryDirectory() as tmp:
                wf = GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
                wf.config = {'search': {'direct_launch_exploration': {'enabled': True, 'host_memory_gib': 4},
                    'electrical_rank': {'enabled': True, 'host_memory_gib': 4, 'window_size': 4}}}
                wf.resource_manager = Mock(); wf.resource_manager.reserve.return_value = nullcontext()
                n, a = desc('n'), desc('a'); pending = [a]
                if guard == 'paired':
                    n.update(family='paired_closure_exchange', paired_closure_evidence={'initial_attempt_slot': 1})
                scorer = Mock(); scorer.completed = {}; scorer.score.return_value = {'local_priority_key_ascending': None}
                pre = {'_electrical_scorer': scorer, '_direct_launch_explorer': object(),
                       'preflight': {'fresh_placement_metrics': {}}}
                if guard == 'S1': pre['last_complement_order_event'] = {'hint': True}
                wf._next_search_descriptor_policy = lambda *args: n
                root = Path(tmp); (root/'search').mkdir()
                state_path = root/'search/direct_launch_exploration_state.json'
                if guard == 'used': state_path.write_text('{"used": true}')
                def dispatch(nominal, pending, records, explorer, state, **kwargs):
                    state.update(used=True, candidate_id='a'); pending.remove(a); pending.append(n)
                    return a, {'override': True}
                with patch('general_reassign.launch_exploration.dispatch_launch', side_effect=dispatch) as call:
                    result = wf._next_search_descriptor(root, pre, [], pending, 16)
                self.assertIs(result, a if guard == 'none' else n)
                self.assertEqual(call.call_count, int(guard == 'none'))
                self.assertEqual(scorer.open_window.call_count, int(guard in ('paired', 'used')))
                if guard == 'none': self.assertTrue(json.loads(state_path.read_text())['used'])


if __name__ == '__main__':
    unittest.main()
