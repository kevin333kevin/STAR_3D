import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.resources import ResourceManager


class ResourceConfigTest(unittest.TestCase):
    def test_reservations_and_auto_workers_use_the_same_configuration(self):
        for resources, memory, headroom in [({}, 64, 64),
                ({'worker_memory_gib': 16, 'system_headroom_gib': 48}, 16, 48)]:
            with self.subTest(resources=resources), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                manifest = root/'manifest.json'
                manifest.write_text(json.dumps({'designs': {'example': {}}}))
                config = root/'config.json'
                config.write_text(json.dumps({'resources': resources}))
                with patch.object(GeneralReassignWorkflow, '_prepare_programs'), \
                        patch('general_reassign.workflow.digest', return_value='test_config'), \
                        patch('general_reassign.workflow.auto_workers', return_value=3) as auto:
                    wf = GeneralReassignWorkflow(work_root=root, out_root=root/'run',
                        search_manifest_path=manifest, evaluation_manifest_path=manifest,
                        config_path=config, designs=['example'], n=8)
                auto.assert_called_once_with(memory_gib=memory, headroom_gib=headroom, requested='auto')
                self.assertEqual(wf.resource_manager.memory_gib, memory)
                self.assertEqual(wf.resource_manager.headroom_gib, headroom)

    def test_legacy_estimate_keeps_original_release_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = ResourceManager(root, memory_gib=16, headroom_gib=64)
            old = {'owner': 'old', 'pid': 123, 'memory_gib': 64, 'workers': 1}
            other = {'owner': 'other', 'pid': 456, 'memory_gib': 32, 'workers': 1}
            manager.state_path.write_text(json.dumps({'reservations': [old, other]}))
            manager.policy_path.write_text(json.dumps({'per_worker_gib_by_pid': {'123': 16}}))
            with patch('general_reassign.resources.available_memory_gib', return_value=132):
                with manager.reserve('new'):
                    rows = json.loads(manager.state_path.read_text())['reservations']
                    self.assertEqual(rows[:2], [old, other])
                    self.assertEqual(rows[2]['memory_gib'], 16)
            rows = json.loads(manager.state_path.read_text())['reservations']
            self.assertEqual(rows, [old, other])
            self.assertEqual([r for r in rows if r != old], [other])
