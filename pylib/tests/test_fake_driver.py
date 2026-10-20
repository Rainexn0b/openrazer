# SPDX-License-Identifier: GPL-2.0-or-later

"""Reset fake sysfs bytes without root, unlinking files, or mutable directories."""

from pathlib import Path
import stat
import tempfile
import unittest

from openrazer._fake_driver import FakeDevice


class FakeDeviceResetTest(unittest.TestCase):
    def test_reset_restores_defaults_and_truncates_empty_endpoints(self):
        with tempfile.TemporaryDirectory() as temporary:
            device = FakeDevice('razerblackwidowchroma', serial='TESTSERIAL', tmp_dir=temporary)
            try:
                path = Path(temporary) / '0003:1532:0203.0001'
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o555)
                device.set('matrix_brightness', '255000')
                device.set('device_serial', 'CHANGEDSERIAL')
                device.set('device_mode', 'stale binary bytes')
                device.set('matrix_effect_static', 'stale effect bytes')
                device.create_endpoints()
                self.assertEqual(device.get('matrix_brightness'), '0')
                self.assertEqual(device.get('device_serial'), 'TESTSERIAL')
                self.assertEqual(device.get('device_mode', binary=True), b'\x00\x00')
                self.assertEqual(device.get('matrix_effect_static', binary=True), b'')
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o555)
            finally:
                device.close()

    def test_existing_open_endpoint_keeps_its_inode_and_sees_reset_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / 'endpoint'
            path.write_bytes(b'old contents longer than the default')
            try:
                with path.open('rb') as reader:
                    inode = path.stat().st_ino
                    directory.chmod(0o555)
                    FakeDevice.create_endpoint(str(path), 0o440, '0x0001')
                    self.assertEqual(path.stat().st_ino, inode)
                    self.assertEqual(reader.read(), b'\x00\x01')
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o440)
                    self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o555)
            finally:
                directory.chmod(0o755)

    def test_empty_and_absent_defaults_both_clear_old_bytes(self):
        for default in (None, '', '0x'):
            with self.subTest(default=default), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / 'endpoint'
                path.write_bytes(b'stale bytes')
                FakeDevice.create_endpoint(str(path), 0o660, default)
                self.assertEqual(path.read_bytes(), b'')


if __name__ == '__main__':
    unittest.main()
