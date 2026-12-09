"""Actual refresh -> reducer -> capacity -> admission regression; no native.

Only the upstream union producer is supplied synthetic descriptors. The
reducer/ordinary planner, capacity solver, persistence and schedulers are real.
"""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from general_reassign import workflow as workflow_module
from general_reassign import failure_reduction
from general_reassign.errors import OrdinaryPlacementFailure
from general_reassign.search_policy import expand_capacity_descriptors


class FeedbackAdmissionIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get('FEEDBACK_TEST_TMP'))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = {'dbu': 1, 'core': [0, 0, 1000, 1], 'die': [0, 0, 1000, 1],
                     'nets': {}, 'hbt_pins': {}, 'instances': {}, 'masters': {},
                     'rows': [{'name': 'r', 'site': 's', 'box': [0, 0, 1000, 1],
                               'origin': [0, 0], 'spacing': 1, 'site_height': 1, 'orient': 'R0'}]}
        for master, width in [('S_bottom', 3), ('S_upper', 3), ('T_bottom', 1001),
                              ('T_upper', 4), ('X_bottom', 1), ('X_upper', 1)]:
            self.data['masters'][master] = {'width': width, 'height': 1, 'site': 's'}
        for name, master, x in [('a', 'S_bottom', 0), ('t', 'T_upper', 500)] + [
                ('d'+str(i), 'X_bottom', 10+i*2) for i in range(13)]:
            self.data['instances'][name] = {'name': name, 'master': master, 'xy': [x, 0],
                'box': [x, 0, x+self.data['masters'][master]['width'], 1],
                'orient': 'R0', 'status': 'PLACED'}
        self.config = {'search': {'descriptor_cap': 4096, 'native_candidate_evaluation_budget': 64,
            'path_feedback': {'descriptor_cap': 512, 'feedback_beam': 8, 'max_segment_cells': 4,
                              'max_union_cells': 16, 'pilot_candidate_attempt_budget': 16},
            'failed_bundle_reduction': {'enabled': True, 'max_roots_per_refresh': 4,
                'max_removed_targets': 8, 'host_placement_attempts_per_root': 8},
            'ordinary_repair': {'search_radius_um': 50, 'max_neighbor_cells': 64, 'max_rows': 32,
                                'allow_reorientation': True},
            'capacity_compensation': {'beam_width': 8, 'branch_width': 16, 'max_donors': 4,
                                      'variants_per_seed': 4}, 'endpoint_bulk': {'enabled': False}}}
        self.entry = {'tier_master_suffixes': {'bottom': '_bottom', 'upper': '_upper'},
                      'constraints': {'ordinary_max_displacement_um': 50,
                                      'tier_capacity': {'bottom': .8, 'upper': .8}}}
        self.preflight = {'data': self.data, 'placement_dir': self.root,
            'descriptors': {'eligible_cells': list(self.data['instances']), 'descriptors': []},
            'control_scope': {'protected_incident_instances': []},
            'preflight': {'fresh_placement_metrics': {}, 'canonical_baseline_fingerprint': 'B',
                          'fixed_B_sha256': 'fixed-B-fixture-hash'}}
        (self.root/'endpoints.tsv').write_text('mode\tendpoint\tslack\tconstrained\n')
        self.wf = self.workflow()
        targets = {'t': 'T_bottom', 'a': 'S_upper'}
        with self.assertRaises(OrdinaryPlacementFailure) as error:
            failure_reduction.legalize(self.data, failure_reduction.preview(self.data, targets), targets,
                suffixes=self.entry['tier_master_suffixes'], displacement_cap_um=50, search_radius_um=50)
        self.failed = {'candidate_id': 'failed-root', 'status': 'failed',
            'descriptor': {'candidate_id': 'failed-root', 'family': 'endpoint_fm', 'lane': 'tns',
                           'bulk_evidence': {'fixture': True}, 'targets': targets},
            'failure_evidence': failure_reduction.failure_evidence(targets, error.exception.target)}
        self.records = [self.failed, {'candidate_id': 'prior-path', 'status': 'failed',
                                     'descriptor': self.old(1)}]
        native_guard = patch.object(workflow_module.NativeRunner, 'run_tcl',
                                    side_effect=AssertionError('native forbidden in host regression'))
        native_guard.start()
        self.addCleanup(native_guard.stop)

    def workflow(self):
        obj = workflow_module.GeneralReassignWorkflow.__new__(workflow_module.GeneralReassignWorkflow)
        obj.config = copy.deepcopy(self.config)
        obj.config_hash = 'fixture-config'
        obj.search = {'designs': {'fixture': self.entry}}
        return obj

    def old(self, bits):
        return {'candidate_id': 'old'+str(bits), 'family': 'path_boundary', 'lane': 'tns',
                'lane_score': 100, 'path_evidence': {'endpoint_slacks': {'e': -1}},
                'targets': {'d'+str(i): 'X_upper' for i in range(13) if bits & (1 << i)},
                'rationale': 'synthetic upstream feedback'}

    def refresh(self, pending, prefix, *, wf=None, preflight=None, records=None):
        # Exercise the actual production method and all downstream helpers.
        # No artificial timing records or mocked reduction success are used.
        with patch.object(workflow_module, 'feedback_unions', return_value=prefix):
            (wf or self.wf)._refresh_path_feedback('fixture', self.root,
                self.preflight if preflight is None else preflight,
                self.records if records is None else records, pending)

    def state(self):
        return json.loads((self.root/'search/feedback_admission_state.json').read_text())

    def test_512_known_prefix_and_zero_score_reduction_reach_last_pool_slot(self):
        pending = [self.old(i) for i in range(1, 4096)]
        records_before = copy.deepcopy(self.records)
        with patch.object(failure_reduction, 'legalize', wraps=failure_reduction.legalize) as host:
            self.refresh(pending, [self.old(i) for i in range(1, 513)])
        self.assertEqual(host.call_count, 1)
        self.assertEqual(len(pending), 4096)
        new = pending[-1]
        self.assertEqual(new['family'], 'geometry_reduced_bundle')
        self.assertEqual(new['lane_score'], 0)
        self.assertEqual(new['targets'], {'a': 'S_upper'})
        self.assertNotIn('t', new['targets'])
        self.assertEqual(self.state()['proposals']['failed-root']['admission_state'], 'queued')
        self.assertEqual(self.records, records_before)

    def test_fairness_precedes_first_512_seed_discard_with_unknown_prefix(self):
        pending = [self.old(i) for i in range(1, 4096)]
        self.refresh(pending, [self.old(i) for i in range(4096, 4608)])
        self.assertEqual(pending[-1]['family'], 'geometry_reduced_bundle')
        refresh = json.loads((self.root/'search/feedback_refresh.jsonl').read_text().splitlines()[-1])
        self.assertEqual(refresh['feedback_expanded_count'], 512)
        self.assertEqual(len(pending), 4096)

    def test_full_pool_persists_then_reloads_and_retries_without_host_replanning(self):
        pending = [self.old(i) for i in range(1, 4097)]
        prefix = [self.old(i) for i in range(1, 513)]
        pristine_preflight = copy.deepcopy(self.preflight)
        with patch.object(failure_reduction, 'legalize', wraps=failure_reduction.legalize) as host:
            self.refresh(pending, prefix)
            state = self.state()
            self.assertEqual(state['processed_roots']['failed-root']['status'], 'proposed')
            self.assertEqual(state['proposals']['failed-root']['admission_state'], 'awaiting_admission')
            self.assertEqual(len(pending), 4096)
            pending.pop()
            with patch.object(workflow_module, 'reduce_failed_bundles',
                              side_effect=AssertionError('admission retry must not rerun reducer')):
                self.refresh(pending, prefix, wf=self.workflow(), preflight=pristine_preflight)
            self.assertEqual(host.call_count, 1)
        new = pending.pop()
        self.assertEqual(new['targets'], {'a': 'S_upper'})
        # Pending-memory loss after an admission is recoverable from the same
        # durable proposal, and an actual attempt prevents re-admission.
        with patch.object(workflow_module, 'reduce_failed_bundles', side_effect=AssertionError('no replan')):
            self.refresh(pending, prefix, wf=self.workflow(), preflight=copy.deepcopy(pristine_preflight))
            self.assertEqual(pending.pop()['targets'], new['targets'])
            records = self.records + [{'candidate_id': new['candidate_id'], 'descriptor': new, 'status': 'failed'}]
            self.refresh(pending, prefix, records=records)
        self.assertEqual(self.state()['proposals']['failed-root']['admission_state'], 'covered_by_attempt')
        self.assertFalse(any(d['targets'] == new['targets'] for d in pending))

    def test_same_invocation_binding_and_postfreeze_guard(self):
        self.refresh([self.old(i) for i in range(1, 4097)], [])
        other = self.workflow()
        other.config['search']['descriptor_cap'] = 4095
        with self.assertRaisesRegex(ValueError, 'binding mismatch'):
            self.refresh([], [], wf=other)
        (self.root/'portfolio.json').write_text('{}')
        with self.assertRaisesRegex(RuntimeError, 'closed after portfolio freeze'):
            self.refresh([], [])

    def test_partial_admission_retains_second_produced_root_for_next_refresh(self):
        self.data['instances']['a2'] = {'name': 'a2', 'master': 'S_bottom', 'xy': [5, 0],
            'box': [5, 0, 8, 1], 'orient': 'R0', 'status': 'PLACED'}
        self.preflight['descriptors']['eligible_cells'].append('a2')
        second = copy.deepcopy(self.failed)
        second['candidate_id'] = 'failed-root-2'
        second['descriptor']['candidate_id'] = 'failed-root-2'
        second['descriptor']['targets'] = {'t': 'T_bottom', 'a2': 'S_upper'}
        second['failure_evidence'] = failure_reduction.failure_evidence(second['descriptor']['targets'], 't')
        self.records.append(second)
        pending = [self.old(i) for i in range(1, 4096)]
        prefix = [self.old(i) for i in range(1, 513)]
        with patch.object(failure_reduction, 'legalize', wraps=failure_reduction.legalize) as host:
            self.refresh(pending, prefix)
            self.assertEqual(host.call_count, 2)
            self.assertEqual(sorted(p['admission_state'] for p in self.state()['proposals'].values()),
                             ['awaiting_admission', 'queued'])
            pending.pop(0)  # An old known map, also covered by prior-path.
            with patch.object(workflow_module, 'reduce_failed_bundles', side_effect=AssertionError('no host retry')):
                self.refresh(pending, prefix, wf=self.workflow())
            self.assertEqual(host.call_count, 2)
        self.assertEqual(len(pending), 4096)
        self.assertEqual([p['admission_state'] for p in self.state()['proposals'].values()], ['queued', 'queued'])
        self.assertEqual({tuple(d['targets']) for d in pending if d['family'] == 'geometry_reduced_bundle'},
                         {('a',), ('a2',)})

    def test_proposal_survives_exception_after_generation_before_expansion(self):
        pending = [self.old(i) for i in range(1, 4096)]
        prefix = [self.old(i) for i in range(1, 513)]
        with patch.object(workflow_module, 'expand_capacity_descriptors', side_effect=RuntimeError('injected interruption')):
            with self.assertRaisesRegex(RuntimeError, 'injected interruption'):
                self.refresh(pending, prefix)
        self.assertEqual(self.state()['proposals']['failed-root']['admission_state'], 'awaiting_admission')
        with patch.object(workflow_module, 'reduce_failed_bundles', side_effect=AssertionError('must reuse saved proposal')):
            self.refresh(pending, prefix, wf=self.workflow())
        self.assertEqual(pending[-1]['targets'], {'a': 'S_upper'})

    def test_feedback_rejects_ineligible_target_and_keeps_capacity_donor_checks(self):
        args = dict(entry=self.entry, options=self.config['search']['capacity_compensation'],
                    cap=512, feedback_records=[], baseline={})
        with self.assertRaisesRegex(ValueError, 'invalid feedback target map'):
            expand_capacity_descriptors(self.data, {'descriptors': [self.old(1)], 'eligible_cells': []},
                                        {'max': {}, 'min': {}}, **args)
        data = {'dbu': 1, 'core': [0, 0, 100, 100], 'instances': {}, 'masters': {}, 'nets': {}, 'hbt_pins': {}}
        for name, master, x, width in [('seed', 'L_bottom', 0, 30), ('d1', 'S_upper', 1, 10),
                                      ('d2', 'S_upper', 2, 10), ('d3', 'S_upper', 3, 10), ('fixed', 'L_upper', 4, 30)]:
            data['instances'][name] = {'master': master, 'xy': [x, 0], 'box': [x, 0, x+width, 1]}
        for size, width in [('L', 30), ('S', 10)]:
            for side in ('upper', 'bottom'):
                data['masters'][size+'_'+side] = {'width': width, 'height': 1}
        entry = copy.deepcopy(self.entry)
        entry['constraints']['tier_capacity'] = {'upper': .006, 'bottom': .003}
        seed = {'candidate_id': 'known-overcap', 'family': 'path_boundary', 'targets': {'seed': 'L_upper'}, 'rationale': 'capacity fixture'}
        result = expand_capacity_descriptors(data, {'descriptors': [seed], 'eligible_cells': ['seed', 'd1', 'd2', 'd3']},
            {'max': {}, 'min': {}}, entry=entry, options=args['options'], cap=512, feedback_records=[], baseline={},
            known_targets={tuple(sorted(seed['targets'].items()))})
        self.assertTrue(result['descriptors'])
        self.assertEqual(set(result['descriptors'][0]['targets']), {'seed', 'd1', 'd2', 'd3'})
        self.assertNotIn('fixed', result['descriptors'][0]['targets'])


if __name__ == '__main__':
    unittest.main()
