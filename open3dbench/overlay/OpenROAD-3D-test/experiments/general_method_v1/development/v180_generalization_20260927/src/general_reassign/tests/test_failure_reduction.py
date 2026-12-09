import copy
import unittest

from general_reassign.errors import OrdinaryPlacementFailure
from general_reassign.failure_reduction import failure_evidence, preview, reduce_failed_bundles
from general_reassign.row_pack import legalize
from general_reassign.search_policy import admit_feedback
from general_reassign.tests.test_local_row_pack import fixture


class FailedBundleReductionTest(unittest.TestCase):
    def setup_case(self):
        data, _ = fixture()
        data['masters']['S_upper'] = dict(data['masters']['S_bottom'])
        data['masters']['T_bottom']['width'] = 16
        targets = {'t': 'T_bottom', 'a': 'S_upper'}
        suffixes = {'upper': '_upper', 'bottom': '_bottom'}
        with self.assertRaises(OrdinaryPlacementFailure) as error:
            legalize(data, preview(data, targets), targets, suffixes=suffixes,
                     displacement_cap_um=5, search_radius_um=5)
        record = {'candidate_id': 'failed_current', 'status': 'failed',
            'descriptor': {'targets': targets, 'lane': 'tns'},
            'failure_evidence': failure_evidence(targets, error.exception.target)}
        kwargs = dict(entry={'tier_master_suffixes': suffixes,
                            'constraints': {'ordinary_max_displacement_um': 5, 'tier_capacity': {'upper': .8, 'bottom': .8}}},
            eligible={'a', 't'}, protected=set(), ordinary_options={'search_radius_um': 5},
            capacity_options={'beam_width': 8, 'branch_width': 16, 'max_donors': 4},
            options={'max_roots_per_refresh': 4, 'max_removed_targets': 8, 'host_placement_attempts_per_root': 8})
        return data, record, kwargs

    def test_failed_combination_proposes_legal_remaining_move_from_unchanged_B(self):
        data, record, kwargs = self.setup_case()
        original = copy.deepcopy((data, record))
        reports = reduce_failed_bundles(data, [record], {'max': {}, 'min': {}}, **kwargs)
        self.assertEqual(reports[0]['status'], 'proposed')
        self.assertEqual(reports[0]['descriptor']['targets'], {'a': 'S_upper'})
        self.assertEqual(reports[0]['removed_targets'], ['t'])
        self.assertEqual(reports[0]['host_steps'][0]['status'], 'ordinary_plan_complete')
        self.assertTrue(reports[0]['descriptor']['failure_reduction_evidence']['fresh_native_transaction_and_STA_required'])
        self.assertEqual((data, record), original)

    def test_unbound_failure_or_processed_root_does_not_create_a_proposal(self):
        data, record, kwargs = self.setup_case()
        self.assertEqual(reduce_failed_bundles(data, [record], {}, processed={'failed_current'}, **kwargs), [])
        record['failure_evidence']['input_targets_sha256'] = 'wrong invocation map'
        self.assertEqual(reduce_failed_bundles(data, [record], {}, **kwargs), [])

    def test_removal_bound_is_enforced_without_claiming_infeasibility(self):
        data, record, kwargs = self.setup_case()
        kwargs['options']['max_removed_targets'] = 0
        report = reduce_failed_bundles(data, [record], {}, **kwargs)[0]
        self.assertEqual(report['status'], 'bounded_failure')
        self.assertNotIn('descriptor', report)

    def test_feedback_pool_does_not_hide_a_new_mechanism_behind_old_high_scores(self):
        old = {'candidate_id': 'old', 'targets': {'a': 'X_upper'}, 'family': 'endpoint_fm',
               'bulk_evidence': {'proxy': True}, 'lane': 'tns', 'lane_score': 100}
        new = {'candidate_id': 'new', 'targets': {'b': 'X_upper'}, 'family': 'geometry_reduced_bundle',
               'lane': 'tns', 'lane_score': 0}
        records = [{'candidate_id': 'old_attempt', 'descriptor': old, 'status': 'failed'}]
        original = copy.deepcopy(records)
        self.assertEqual(admit_feedback([old, new], records, {}, 1), [new])
        self.assertEqual(records, original)


if __name__ == '__main__':
    unittest.main()
