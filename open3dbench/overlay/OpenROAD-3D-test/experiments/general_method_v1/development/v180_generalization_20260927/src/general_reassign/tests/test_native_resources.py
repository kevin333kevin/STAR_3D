import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from general_reassign.runner import NativeRunner


class NativeResourcesTest(unittest.TestCase):
    def test_configured_container_limit_and_no_repeated_hash_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, program = root/'bundle', root/'program'
            bundle.mkdir()
            program.mkdir()
            script = program/'test.tcl'
            script.write_text('puts done\n')
            runner = NativeRunner(image='fixture', program_root=program, memory_gib=16)
            with patch('general_reassign.common.sha256', side_effect=AssertionError('hash forbidden')), \
                    patch('general_reassign.runner.subprocess.run',
                          return_value=SimpleNamespace(returncode=0, stdout='done\n')) as run:
                result = runner.run_tcl(script=script, bundle=bundle, work=root/'out',
                    environment={}, label='fixture')
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index('--memory')+1], '16g')
            self.assertEqual(argv[argv.index('--memory-swap')+1], '16g')
            self.assertFalse(result['log']['hash_computed'])
            self.assertEqual(Path(result['log']['path']).read_text(), 'done\n')

    def test_named_records_preserve_two_serial_native_invocations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle, program, work = root/'bundle', root/'program', root/'out'
            bundle.mkdir()
            program.mkdir()
            script = program/'test.tcl'
            script.write_text('puts done\n')
            runner = NativeRunner(
                image='fixture', program_root=program, memory_gib=1)
            with patch('general_reassign.runner.subprocess.run',
                       return_value=SimpleNamespace(returncode=0,
                                                    stdout='done\n')):
                for side in ('bottom', 'upper'):
                    runner.run_tcl(
                        script=script, bundle=bundle, work=work,
                        environment={}, label=side,
                        record_stem='process_' + side)
            for side in ('bottom', 'upper'):
                self.assertEqual((work / f'process_{side}.log').read_text(),
                                 'done\n')
                self.assertTrue((work /
                                 f'process_{side}.result.json').is_file())
            self.assertFalse((work / 'process.log').exists())
