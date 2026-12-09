import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from general_reassign import cli, manifests
from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.tests.test_complement_order import BASE, parent, union, observation


class ManifestDispatchTest(unittest.TestCase):
    def test_workflow_dispatch_retains_two_priority_limit_after_state_reload(self):
        root = Path(__file__).resolve().parents[3]
        wf = GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
        wf.config = {'search': {'complement_order': {'enabled': True}}}
        wf.search = {'designs': {'unseen_core': {'tier_master_suffixes': {'upper': '_upper', 'bottom': '_bottom'}}}}
        names = ['seed', 'a', 'b', 'c', 'x']
        pre = {'preflight': {'design': 'unseen_core', 'fresh_placement_metrics': BASE},
               'data': {'instances': {n: {'master': 'M_bottom'} for n in names}},
               'descriptors': {'eligible_cells': names}, 'complement_observations': observation()}
        records = [parent()]
        pending = [union('high', ['x'], 100), union('p1', ['a']), union('p2', ['a','b']), union('p3', ['a','b','c'])]
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            selected = []
            for _ in range(3):
                descriptor = wf._next_search_descriptor(Path(tmp), pre, records, pending, 16)
                selected.append(descriptor['candidate_id'])
                records.append({'candidate_id': descriptor['candidate_id'], 'descriptor': descriptor, 'status': 'failed'})
                pre.pop('complement_order_state')
            self.assertEqual(selected, ['p1', 'p2', 'high'])
            self.assertEqual(json.loads((Path(tmp)/'search/complement_order_state.json').read_text())['priority_used'], 2)

    def test_cli_accepts_manifest_label_and_uses_its_own_runtime(self):
        captured = {}
        class Workflow:
            def __init__(self, **kwargs):
                captured.update(kwargs)
            def run(self):
                return {'synthetic': True}
        with patch.object(cli, 'GeneralReassignWorkflow', Workflow), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['optimize', '--search-manifest', 's.json', '--evaluation-manifest', 'e.json',
                '--config', 'external/config.json', '--out', 'external/runs', '--design', 'unseen_core']), 0)
        self.assertEqual(captured['designs'], ['unseen_core'])
        self.assertEqual(captured['work_root'], Path(cli.__file__).resolve().parents[2])

    def test_controller_defaults_to_available_config_scope_then_new_manifest(self):
        root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            tmp = Path(tmp)
            cfg = tmp/'config.json'
            cfg.write_text(json.dumps({'active_designs': ['aes', 'dynamic_node', 'ibex', 'jpeg']}))
            def make(names):
                for file in ('search.json', 'eval.json'):
                    (tmp/file).write_text(json.dumps({'designs': {n: {} for n in names}}))
                with patch.object(GeneralReassignWorkflow, '_prepare_programs'):
                    return GeneralReassignWorkflow(work_root=tmp, out_root=tmp/'run',
                        search_manifest_path=tmp/'search.json', evaluation_manifest_path=tmp/'eval.json',
                        config_path=cfg, designs=None, n=8, max_workers=1)
            self.assertEqual(make(['aes', 'jpeg', 'bp_fe']).designs, ['aes', 'jpeg'])
            self.assertEqual(make(['unseen_core']).designs, ['unseen_core'])

    def test_evaluation_catalog_can_contain_one_new_compatible_design(self):
        root = Path(__file__).resolve().parents[3]
        contract = {'iterations': [0,1], 'selected_iteration': 1, 'threads': 8, 'seed': 0,
            'ideal_clock': True, 'routing_layers': ['metal2','metal20'], 'repair_calls': 0,
            'guide_rc_fallback': False, 'drt_args': '-droute_end_iter 1'}
        entry = {k: {} for k in ('fixed_B','sdc','backend_binary','baseline_metrics','environment_manifest')}
        entry['contract'] = contract
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = Path(tmp)/'evaluation.json'
            path.write_text(json.dumps({'access': 'evaluator_only_after_portfolio_freeze', 'designs': {'unseen_core': entry}}))
            with patch.object(manifests, '_assert_record', return_value=path):
                self.assertEqual(list(manifests.validate_evaluation_manifest(path)['designs']), ['unseen_core'])


if __name__ == '__main__':
    unittest.main()
