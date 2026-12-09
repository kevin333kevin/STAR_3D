"""Budget4 physical-input reuse and orchestration failure modes; no EDA runs."""
import copy
from concurrent.futures import Future
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'taiwei/overlay/v003_budget4'
sys.path.insert(0, str(PACKAGE))
import budget4_runtime as runtime
import run_portable as controller


def module_from_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def file(self, path, data=b'fixture'):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return runtime.artifact(path)

    def history(self):
        self.policy = runtime.POLICIES[0]
        self.config = dict(evaluation={'policy': 'fixed'}, objective={'target_percent': 20})
        identity = {key: {'fixture': key} for key in runtime.IDENTITY_KEYS}
        identity['environment'] = dict(NUM_CORES='8')
        self.features = dict(cache_identity=identity)
        self.history_root = self.root / 'history'
        runtime.write(self.history_root / 'features/features.json', self.features)
        base = self.history_root / 'aes/policies' / self.policy
        runtime.write(base / 'config.json', self.config)
        runtime.write(self.history_root / 'aes/final_report.json', dict(portfolio=dict(
            all_policy_search_closed=True, candidates=[dict(policy=self.policy, candidate_id='old')])) )
        self.old = dict(candidate_id='old', canonical_solution_fingerprint='same-state')
        self.frozen = dict(candidate_id='new', canonical_solution_fingerprint='same-state')
        for field in ('grt_odb', 'grt_inventory', 'grt_sdc'):
            content = b'# SDC\n# Created by write_sdc\n# Fri Oct 30 08:00:00 2026\ncreate_clock -period 1 clk\n' if field == 'grt_sdc' else field.encode()
            self.old[field] = self.file('old/' + field, content)
            self.frozen[field] = self.file('new/' + field, content)
        self.search = base / 'candidates/old/search_result.json'
        runtime.write(self.search, self.old)
        self.final = base / 'candidates/old/final/final_result.json'
        self.result = dict(candidate_id='old', status='complete', physical_passed=True, timing_passed=True,
            metrics=dict(setup_wns_ns=-0.1, setup_tns_ns=-0.2, power_total_w=1.0, design_area_um2=2.0),
            routed_artifacts={name: self.file('routed/' + name) for name in
                ('6_final.odb', '6_final.def', '6_final.sdc', '6_final.spef', '6_final.v')})
        runtime.write(self.final, self.result)

    def reuse(self):
        return runtime.try_saved_route(self.history_root, 'aes', self.policy, self.frozen,
                                       self.features, self.config)

    def test_only_the_known_sdc_date_comment_may_differ(self):
        a = self.file('a.sdc', b'# x\n# Created by write_sdc\n# Fri Oct 30 08:00:00 2026\ncreate_clock -period 1 clk\n')
        b = self.file('b.sdc', Path(a['path']).read_bytes().replace(b'08:00:00', b'09:00:00'))
        self.assertTrue(runtime.equal_generated_sdc(a['path'], b['path']))
        for change in (lambda x: x.replace(b'-period 1', b'-period 2'),
                       lambda x: x.replace(b'09:00:00', b'not a date'),
                       lambda x: x.replace(b'\n', b'\r\n')):
            Path(b['path']).write_bytes(change(Path(b['path']).read_bytes()))
            self.assertFalse(runtime.equal_generated_sdc(a['path'], b['path']))

    def test_exact_saved_final_preserves_inputs_and_relabels_only_its_id(self):
        self.history()
        before = self.final.read_bytes()
        record, reason = self.reuse()
        self.assertIsNone(reason)
        self.assertEqual(record['new_drt_calls'], 0)
        self.assertEqual(record['result']['candidate_id'], self.policy + ':new')
        self.assertEqual(self.final.read_bytes(), before)

    def test_changed_native_threads_or_physical_boundary_forbids_reuse(self):
        self.history()
        for key in runtime.IDENTITY_KEYS:
            original = self.features['cache_identity'][key]
            self.features['cache_identity'][key] = dict(changed=True)
            with self.subTest(boundary=key):
                self.assertIsNone(self.reuse()[0])
            self.features['cache_identity'][key] = original

    def test_same_fingerprint_with_different_odb_is_a_cache_miss(self):
        self.history()
        self.frozen['grt_odb'] = self.file('different.odb', b'changed-physical-state')
        self.assertIsNone(self.reuse()[0])

    def test_failed_or_missing_handoff_cannot_be_reused(self):
        self.history()
        result = copy.deepcopy(self.result)
        result['status'] = 'failed'
        runtime.write(self.final, result)
        self.assertIsNone(self.reuse()[0])
        runtime.write(self.final, self.result)
        Path(self.result['routed_artifacts']['6_final.odb']['path']).unlink()
        self.assertIsNone(self.reuse()[0])

    def test_changed_evaluation_configuration_forbids_reuse(self):
        self.history()
        self.config['evaluation']['policy'] = 'different'
        self.assertIsNone(self.reuse()[0])

    def test_receipt_cannot_cross_invocations_or_exceed_router_budget(self):
        self.history()
        result = dict(self.result, candidate_id=self.policy + ':new', actual_route_calls=dict(detailed_route=1, step_dr=0))
        record = dict(qualified_candidate_id=result['candidate_id'], binding={'invocation': 'one'},
                      evaluation_kind='new_drt', new_drt_calls=1, result=result)
        runtime.validate_receipt(record, result['candidate_id'], record['binding'])
        with self.assertRaises(ValueError):
            runtime.validate_receipt(record, result['candidate_id'], {'invocation': 'two'})
        record['new_drt_calls'] = 2
        with self.assertRaises(ValueError):
            runtime.validate_receipt(record, result['candidate_id'], record['binding'])

    def test_ambiguous_dispatch_refuses_another_route(self):
        dispatch = self.root / 'dispatch.json'
        runtime.write(dispatch, dict(dispatched=True))
        with self.assertRaisesRegex(ValueError, 'automatic DRT replay is forbidden'):
            runtime.refuse_unfinished_dispatch(dispatch, self.root / 'candidate')

    def test_handoff_checks_every_source_before_publishing_and_rejects_edits(self):
        records = {'6_final.odb': self.file('source.odb')}
        out = self.root / 'out'
        out.mkdir()
        runtime.commit_handoff(out, records, dict(source='fixture'))
        self.assertEqual((out / 'selected_handoff/6_final.odb').read_bytes(), b'fixture')
        (out / 'selected_handoff/6_final.odb').write_bytes(b'edited')
        with self.assertRaises(ValueError):
            runtime.commit_handoff(out, records, dict(source='fixture'))
        bad = dict(records, missing=dict(path=str(self.root / 'absent'), bytes=0, sha256='0' * 64))
        with self.assertRaises(ValueError):
            runtime.commit_handoff(self.root / 'not_created', bad, {})
        self.assertFalse((self.root / 'not_created').exists())

    def test_duplicate_frozen_physical_states_are_rejected(self):
        base = self.root / 'run'
        rows = [dict(policy=runtime.POLICIES[0], candidate_id=str(i), canonical_solution_fingerprint='same') for i in range(2)]
        runtime.write(base / 'aes/portfolio.json', dict(all_policy_search_closed=True,
            final_feedback_to_search=False, n_selected=2, candidates=rows))
        with self.assertRaisesRegex(ValueError, 'duplicated'):
            runtime.checked_frozen(base, 'aes')


if __name__ == "__main__": unittest.main()
