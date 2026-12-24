"""Check recovery safeguards without opening any real device."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import syco_recovery as rescue


class ImagingTests(unittest.TestCase):
    def setUp(self):
        self.disk = dict(path='/dev/test', size=4096, serial='unit-test', children=[dict(path='/dev/test1')])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.fs = dict(source='/dev/other', fstype='ext4')
        for target, value in [('devices', [self.disk]), ('storage', self.fs)]:
            mock = patch.object(rescue, target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_mounted_and_same_disk(self):
        self.disk['children'][0]['mountpoints'] = ['/media/data']
        with self.assertRaisesRegex(ValueError, 'mounted'):
            rescue.prepare(self.disk, self.folder)
        self.disk['children'][0]['mountpoints'] = []
        self.fs['source'] = '/dev/test1'
        with self.assertRaisesRegex(ValueError, 'different physical drive'):
            rescue.prepare(self.disk, self.folder)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_wrong_disk_or_link_never_resumes(self):
        _, log = rescue.prepare(self.disk, self.folder)
        log.touch()
        image = log.with_suffix('.img')
        image.touch()
        self.disk['path'] = '/dev/renumbered'
        cmd, _ = rescue.prepare(self.disk, log.parent, resume=True)
        self.assertIn('--check-input-size', cmd)
        self.disk['serial'] = 'other'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            rescue.prepare(self.disk, log.parent, resume=True)
        self.disk['serial'] = 'unit-test'
        image.unlink()
        image.symlink_to(log)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            rescue.prepare(self.disk, log.parent, resume=True)

    def test_small_or_fat_destination(self):
        self.disk['size'] = 10**12
        self.fs['fstype'] = 'vfat'
        with self.assertRaisesRegex(ValueError, 'FAT32'):
            rescue.prepare(self.disk, self.folder)
        self.fs['fstype'] = 'ext4'
        with patch.object(rescue.shutil, 'disk_usage') as usage:
            usage.return_value.free = 1000
            with self.assertRaisesRegex(ValueError, 'Insufficient'):
                rescue.prepare(self.disk, self.folder)

    def test_short_image_is_not_complete(self):
        (self.folder / 'disk.img').write_bytes(b'partial')
        with patch.object(rescue.sp, 'call', return_value=0):
            self.assertFalse(rescue.complete(self.folder / 'disk.map', 4096))


if __name__ == '__main__':
    unittest.main()
