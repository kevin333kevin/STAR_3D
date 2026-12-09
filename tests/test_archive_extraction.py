"""Exercise archive installation with real compressed tar streams."""
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from common import sha
from data import extract


@unittest.skipUnless(shutil.which('zstd'), 'zstd is required for archive installation')
class ArchiveExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / 'data'

    def archive(self, name, *, symlink=False):
        raw = self.root / 'sample.tar'
        with tarfile.open(raw, 'w') as tar:
            member = tarfile.TarInfo(name)
            if symlink:
                member.type = tarfile.SYMTYPE
                member.linkname = '../outside'
                tar.addfile(member)
            else:
                member.size = 7
                tar.addfile(member, io.BytesIO(b'fixture'))
        archive = self.root / 'sample.tar.zst'
        subprocess.run(['zstd', '-q', '-f', str(raw), '-o', str(archive)], check=True)
        return archive

    def test_valid_stream(self):
        archive = self.archive('open3dbench/aes/inputs/example.txt')
        extract(archive, self.out, sha(archive))
        self.assertEqual((self.out / 'open3dbench/aes/inputs/example.txt').read_bytes(), b'fixture')

    def test_hash_mismatch_precedes_extraction(self):
        archive = self.archive('safe.txt')
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            extract(archive, self.out, '0' * 64)
        self.assertFalse(self.out.exists())

    def test_parent_traversal_is_rejected(self):
        archive = self.archive('../outside')
        with self.assertRaisesRegex(ValueError, 'Unsafe archive member'):
            extract(archive, self.out, sha(archive))
        self.assertFalse((self.root / 'outside').exists())

    def test_archive_symlink_is_rejected(self):
        archive = self.archive('link', symlink=True)
        with self.assertRaisesRegex(ValueError, 'Unsafe archive member'):
            extract(archive, self.out, sha(archive))

    def test_existing_file_is_preserved(self):
        archive = self.archive('existing.txt')
        self.out.mkdir()
        target = self.out / 'existing.txt'
        target.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, 'Refusing to overwrite'):
            extract(archive, self.out, sha(archive))
        self.assertEqual(target.read_bytes(), b'original')

    def test_existing_symlink_ancestor_is_rejected(self):
        archive = self.archive('link/escaped.txt')
        self.out.mkdir()
        outside = self.root / 'outside'
        outside.mkdir()
        (self.out / 'link').symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Refusing symlink ancestor'):
            extract(archive, self.out, sha(archive))
        self.assertFalse((outside / 'escaped.txt').exists())


if __name__ == '__main__':
    unittest.main()
