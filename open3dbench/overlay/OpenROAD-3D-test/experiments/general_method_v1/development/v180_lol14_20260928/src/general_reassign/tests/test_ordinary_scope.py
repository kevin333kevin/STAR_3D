import copy
import json
from contextlib import ExitStack, nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from general_reassign import ordinary_scope, workflow
from general_reassign.errors import OrdinaryPlacementFailure
from general_reassign.row_pack import legalize as row_legalize
from general_reassign.placement import physical_audit
from general_reassign.tests.test_local_row_pack import fixture

SUFFIXES = {'upper': '_upper', 'bottom': '_bottom'}
CONFIG = json.loads((Path(__file__).resolve().parents[3] / 'config.json').read_text())['search']['ordinary_repair']


class OrdinaryScopeTest(unittest.TestCase):
    def invoke(self, before=None, after=None, cap=50, config=None, report=None):
        return ordinary_scope.legalize(before or {}, after or {}, {'t': 'T_bottom'},
            suffixes=SUFFIXES, displacement_cap_um=cap, protected={'a'},
            config=CONFIG if config is None else config, report=report)

    def test_common_schedule_stops_at_each_success_and_keeps_entry_cap(self):
        for cap in (45, 50):
            for failures in range(3):
                report = {}
                with patch.object(ordinary_scope, 'legalize_local_rows', side_effect=
                        [OrdinaryPlacementFailure('t') for _ in range(failures)] + [{'placements': {'kept': {}}}]) as run:
                    result = self.invoke(cap=cap, report=report)
                calls = run.call_args_list
                self.assertEqual([(c.kwargs['max_neighbor_cells'], c.kwargs['search_radius_um']) for c in calls],
                                 [(64, 50), (128, 100), (256, 200)][:failures+1])
                self.assertTrue(all(c.kwargs['displacement_cap_um'] == cap and c.kwargs['max_rows'] == 32
                                    and c.kwargs['protected'] == {'a'} and c.kwargs['allow_reorientation'] for c in calls))
                self.assertEqual(report['successful_scope']['index'], failures)
                self.assertEqual(result['placements'], {'kept': {}})
                self.assertEqual(result['search_radius_um'], calls[-1].kwargs['search_radius_um'])

    def test_exhaustion_preserves_last_structured_failure_and_all_attempts(self):
        errors = [OrdinaryPlacementFailure(n) for n in ('first', 'second', 'last')]
        report = {}
        with patch.object(ordinary_scope, 'legalize_local_rows', side_effect=errors) as run:
            with self.assertRaises(OrdinaryPlacementFailure) as error:
                self.invoke(report=report)
        self.assertIs(error.exception, errors[-1])
        self.assertEqual(run.call_count, 3)
        self.assertEqual([a['target'] for a in report['attempts']], ['first', 'second', 'last'])
        self.assertIsNone(report['successful_scope'])

    def test_nonordinary_error_never_retries(self):
        report = {}
        with patch.object(ordinary_scope, 'legalize_local_rows', side_effect=ValueError('row audit')) as run:
            with self.assertRaisesRegex(ValueError, 'row audit'):
                self.invoke(report=report)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(report['attempts'][0]['status'], 'error')

    def test_disabled_scope_and_uncapped_manifest_semantics(self):
        with patch.object(ordinary_scope, 'legalize_local_rows', side_effect=OrdinaryPlacementFailure('t')) as run:
            with self.assertRaises(OrdinaryPlacementFailure):
                self.invoke(config={})
            self.assertEqual(run.call_count, 1)
            run.reset_mock()
            with self.assertRaises(OrdinaryPlacementFailure):
                self.invoke(cap=None)
            self.assertEqual(run.call_count, 3)
            self.assertTrue(all(c.kwargs['displacement_cap_um'] is None for c in run.call_args_list))

    def test_real_pack_retry_discards_failed_work_and_retains_collateral(self):
        before, after = fixture()
        originals = copy.deepcopy((before, after))
        # Zero neighbors makes the small synthetic row fail initially; only
        # the scope changes on retry. Production config remains 64/128/256.
        config = {**CONFIG, 'max_neighbor_cells': 0}
        report = {}
        result = self.invoke(before, after, cap=5, config=config, report=report)
        self.assertEqual([a['status'] for a in report['attempts']], ['ordinary_failed', 'passed'])
        self.assertEqual((before, after), originals)
        self.assertEqual(set(result['ordinary_repair']), {'b', 'c'})
        self.assertEqual(result['instances']['a'], before['instances']['a'])
        audit = physical_audit(before, {**after, 'instances': result['instances']}, suffixes=SUFFIXES,
            targets={'t': 'T_bottom'}, displacement_cap_um=5, capacity_fraction={'upper': .8, 'bottom': .8},
            hbt_budget_um=10, ordinary_records=result['placements'], protected_instances={'a'})
        self.assertTrue(audit['passed'], audit)

    def test_real_pack_cumulative_cap_survives_radius200(self):
        before, after = fixture()
        after['instances']['b'].update(xy=[5, 0], box=[5, 0, 8, 1])
        original = copy.deepcopy(after)
        report = {}
        with self.assertRaises(OrdinaryPlacementFailure):
            self.invoke(before, after, cap=2, report=report)
        self.assertEqual(len(report['attempts']), 3)
        self.assertEqual(after, original)

    def exercise_workflow(self, hbt_fails):
        before, after = fixture()
        original = copy.deepcopy((before, after))
        placement = row_legalize(before, after, {'t': 'T_bottom'}, suffixes=SUFFIXES,
                                displacement_cap_um=5, protected={'a'})
        entry = {'tier_master_suffixes': SUFFIXES,
                 'constraints': {'ordinary_max_displacement_um': 5, 'tier_capacity': {'upper': .8, 'bottom': .8},
                                 'hbt': {'local_repair_budget_um': 10}}}
        agent = workflow.GeneralReassignWorkflow.__new__(workflow.GeneralReassignWorkflow)
        agent.config = {'search': {'ordinary_repair': copy.deepcopy(CONFIG)}}
        agent.search = {'designs': {'synthetic': entry}}
        agent.resource_manager = Mock()
        agent.resource_manager.reserve.side_effect = lambda *a, **k: nullcontext()
        runner = Mock()
        agent._runner = Mock(return_value=runner)
        agent._script = Mock(return_value=Path('unused.tcl'))
        preflight = {'data': before, 'descriptors': {'eligible_cells': ['t']}, 'clock_nets': [], 'protected_nets': [],
                     'control_scope': {'protected_incident_instances': ['a'], 'protected_hbts': []}}
        descriptor = {'candidate_id': 'synthetic', 'targets': {'t': 'T_bottom'}}
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            preflight['bundle'] = root
            mocks = {}
            patches = {
                'plan_migration': {'return_value': {'targets': descriptor['targets'], 'edits': []}},
                'emit_transaction_tcl': {'return_value': ''},
                'parse': {'return_value': after},
                'audit_transaction': {'return_value': {'passed': True}},
                'logical_signature': {'return_value': 'synthetic'},
                'make_contract': {'return_value': {'synthetic_contract': True}},
                '_copy_if_needed': {'return_value': None},
                # Stop before a geometry/native call; inspect everything handed
                # to the actual geometry writer boundary without running native.
                'emit_geometry_tcl': {'side_effect': RuntimeError('test geometry boundary')},
            }
            for name, options in patches.items():
                mocks[name] = stack.enter_context(patch.object(workflow, name, **options))
            hbt = stack.enter_context(patch.object(workflow, 'legalize_hbts',
                **({'side_effect': ValueError('bounded HBT failure')} if hbt_fails else
                   {'return_value': {'instances': placement['instances'], 'hbts': {}, 'budget_um': 10, 'grid_step_dbu': 1}})))
            run = stack.enter_context(patch.object(ordinary_scope, 'legalize_local_rows', side_effect=
                [OrdinaryPlacementFailure('t'), OrdinaryPlacementFailure('t'), placement]))
            result = agent._search_candidate('synthetic', root, preflight, descriptor)
            saved = json.loads((root / 'candidates/synthetic/search_result.json').read_text())
            self.assertEqual(saved['ordinary_scope'], result['ordinary_scope'])
            self.assertEqual(run.call_count, 3)
            for call in run.call_args_list:
                self.assertIs(call.args[0], before)
                self.assertIs(call.args[1], after)
                self.assertIs(call.args[2], descriptor['targets'])
            self.assertEqual((before, after), original)
            self.assertEqual(runner.run_tcl.call_count, 2)  # mocked topology + inventory only
            self.assertEqual(result['ordinary_scope']['successful_scope']['index'], 2)
            self.assertEqual(hbt.call_count, 1)
            self.assertEqual(hbt.call_args.kwargs['budget_um'], 10)
            self.assertEqual(set(hbt.call_args.args[2]['ordinary_placements']), {'t', 'b', 'c'})
            if hbt_fails:
                self.assertEqual(result['failure_reason'], 'bounded HBT failure')
                mocks['make_contract'].assert_not_called()
            else:
                records = mocks['emit_geometry_tcl'].call_args.args[0]
                self.assertEqual(records, mocks['make_contract'].call_args.args[2])
                self.assertEqual(set(records), {'t', 'b', 'c'})
                self.assertEqual(set(mocks['make_contract'].call_args.kwargs['collateral_summary']), {'b', 'c'})
                saved_plan = json.loads((root / 'candidates/synthetic/placement_plan.json').read_text())
                self.assertEqual(saved_plan['search_radius_um'], 200)
                self.assertEqual(saved_plan['ordinary_scope'], saved['ordinary_scope'])

    def test_workflow_hbt_failure_cannot_trigger_scope_retry(self):
        self.exercise_workflow(hbt_fails=True)

    def test_workflow_passes_all_collateral_to_contract_and_geometry_writer(self):
        self.exercise_workflow(hbt_fails=False)


if __name__ == '__main__':
    unittest.main()
