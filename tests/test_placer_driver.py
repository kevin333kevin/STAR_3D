"""Verify argument transport to an external process without invoking a placer."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from placer_driver import execute, load_entry


class PlacerDriverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'input with spaces;literal.txt'
        self.source.write_bytes(b'argument transport fixture')
        self.target = self.root / 'output with spaces.txt'
        self.config = self.root / 'placers.json'

    def configure(self, command):
        self.config.write_text(json.dumps({'methods': {'cadb1051': {'argv': command}}}))

    def test_arguments_are_preserved_without_shell_expansion(self):
        self.configure([sys.executable, '-c',
            'import pathlib,sys;pathlib.Path(sys.argv[2]).write_bytes(pathlib.Path(sys.argv[1]).read_bytes())',
            '{input}', '{output}'])
        execute(self.config, self.source, self.target, 'cadb1051', 'aes')
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_missing_tool_is_rejected_before_synthesis(self):
        self.configure([str(self.root / 'missing-tool'), '{input}', '{output}'])
        with self.assertRaisesRegex(ValueError, 'executable is unavailable'):
            load_entry(self.config, 'cadb1051')

    def test_success_exit_requires_actual_output(self):
        self.configure([sys.executable, '-c', 'pass', '{input}', '{output}'])
        with self.assertRaisesRegex(ValueError, 'nonempty native output'):
            execute(self.config, self.source, self.target, 'cadb1051', 'aes')

    def test_existing_output_is_preserved(self):
        self.configure([sys.executable, '-c', 'raise SystemExit(99)', '{input}', '{output}'])
        self.target.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, 'Refusing to overwrite'):
            execute(self.config, self.source, self.target, 'cadb1051', 'aes')
        self.assertEqual(self.target.read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
