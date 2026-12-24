import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import syco_backup as backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_ai_globs_are_case_insensitive_and_ignore_links(self):
        query = backup.ai_patterns('intro\nSYCO_PATTERNS: *invoice*.pdf; *.xlsx\n')
        self.folder.joinpath('Invoice 2026.PDF').write_bytes(b'test')
        self.folder.joinpath('link.xlsx').symlink_to('/etc/passwd')
        self.folder.joinpath('other').symlink_to('/etc', target_is_directory=True)
        self.assertEqual(backup.search(self.folder, backup.patterns(query)), ([('Invoice 2026.PDF', 4)], 0))
        with self.assertRaises(ValueError):
            backup.ai_patterns('SYCO_PATTERNS: ../../*')

    def test_different_partition_same_disk(self):
        with patch('syco_recovery.storage', return_value={'source':'/dev/sda3'}), \
             patch.object(backup.sp, 'check_output', return_value='/dev/sda3 part\n/dev/sda disk\n'):
            with self.assertRaisesRegex(ValueError, 'different physical'):
                backup.destination({'disk':'/dev/sda'}, self.folder, 3)
        self.assertFalse(list(self.folder.iterdir()))

    def test_copy_verified_and_existing_file_preserved(self):
        def copy(data):
            return backup.receive(io.BytesIO(data), self.folder, 'docs/note.txt',len(data), lambda:False)
        self.assertEqual(copy(b'abc'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
        with self.assertRaises(FileExistsError):
            copy(b'changed')
        self.assertEqual((self.folder/'docs/note.txt').read_bytes(),b'abc')

    def test_cancel_and_short_read_remove_partial_output(self):
        for cancelled in (False,True):
            with self.assertRaises(OSError):
                backup.receive(io.BytesIO(b'a'),self.folder,'file',5,lambda:cancelled)
            self.assertFalse((self.folder/'file').exists())


if __name__ == '__main__':
    unittest.main()
