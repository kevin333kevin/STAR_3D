import copy
import unittest
from unittest.mock import patch

from general_reassign import hbt_repair_dispatch as dispatch


def fixture(count):
    before = {'dbu': 1000, 'instances': {}}
    after = {'instances': {}}
    edits = []
    for index in range(count):
        name = f'hbt_{index}'
        xy = [index * 100000, 10000]
        after['instances'][name] = {
            'master': 'HBT_TOPIN', 'xy': xy,
            'box': [xy[0], xy[1], xy[0] + 1000, xy[1] + 1000],
        }
        edits.append({'old_hbts': [], 'hbt': {'name': name, 'xy': xy}})
    return before, after, {'edits': edits}


CONFIG = {
    'enabled': True,
    'policy': 'mandatory_optional_envelope_component_order',
    'aggregate_mandatory_joint_limit': 384,
    'max_extra_slots_cap': 512,
    'limits': {
        'max_chain_depth': 8, 'max_extra_slots': 256,
        'owner_visits_per_demand': 1024, 'total_owner_visits': 16384,
    },
}
OPTIONS = {'budget_um': 1, 'point_fallback': {
    'enabled': True, 'max_component_mobile': 64,
}}


class MassHbtDispatchTests(unittest.TestCase):
    def test_aggregate_limit_selects_vacancy_without_infeasibility_claim(self):
        before, after, plan = fixture(385)
        snapshot = copy.deepcopy((before, after, plan))
        result = dispatch.repair_order(before, after, plan, CONFIG, OPTIONS)
        self.assertEqual(result['order'], 'vacancy_first')
        self.assertEqual(result['reason'],
                         'aggregate_mandatory_exceeds_joint_host_budget')
        self.assertFalse(result['physical_infeasibility_claim'])
        self.assertEqual((before, after, plan), snapshot)

    def test_aggregate_limit_also_applies_when_component_already_large(self):
        before, after, plan = fixture(523)
        component_result = {
            'order': 'vacancy_first',
            'reason': 'mandatory_envelope_component_exceeds_existing_point_limit',
            'component_size_lower_bound': 73,
            'physical_infeasibility_claim': False,
        }
        with patch.object(dispatch, 'choose_order',
                          return_value=component_result):
            result = dispatch.repair_order(before, after, plan,
                                           CONFIG, OPTIONS)
        self.assertEqual(result['order'], 'vacancy_first')
        self.assertEqual(result['reason'],
                         'aggregate_mandatory_exceeds_joint_host_budget')
        self.assertEqual(result['component_dispatch'], component_result)
        self.assertEqual(result['mandatory_count'], 523)

    def test_vacancy_limit_covers_growth_and_joint_is_skipped(self):
        before, after, plan = fixture(385)
        with patch.object(dispatch, 'vacancy_repair', return_value={
                'status': 'assigned'}) as vacancy, patch.object(
                dispatch, 'joint_repair') as joint:
            result = dispatch.repair(before, after, plan,
                                     vacancy_chain=CONFIG, **OPTIONS)
        self.assertEqual(result['status'], 'assigned')
        self.assertEqual(vacancy.call_args.kwargs['limits']['max_extra_slots'],
                         417)
        self.assertEqual(CONFIG['limits']['max_extra_slots'], 256)
        joint.assert_not_called()

    def test_bounded_vacancy_failure_does_not_retry_unbounded_joint(self):
        before, after, plan = fixture(385)
        with patch.object(dispatch, 'vacancy_repair', return_value={
                'status': 'bounded_no_vacancy_chain'}) as vacancy, patch.object(
                dispatch, 'joint_repair') as joint:
            with self.assertRaises(dispatch.BoundedVacancyFailure) as caught:
                dispatch.repair(before, after, plan,
                                vacancy_chain=CONFIG, **OPTIONS)
        self.assertEqual(caught.exception.repair_dispatch['order'],
                         'vacancy_first')
        self.assertIn('joint solver skipped',
                      caught.exception.joint_repair_failure)
        vacancy.assert_called_once()
        joint.assert_not_called()


if __name__ == '__main__':
    unittest.main()
