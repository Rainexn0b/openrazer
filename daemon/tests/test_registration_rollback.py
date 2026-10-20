# SPDX-License-Identifier: GPL-2.0-or-later

import unittest
from unittest.mock import Mock

from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.device import DeviceCollection


class RegistrationRollbackTest(unittest.TestCase):
    def setUp(self):
        self.daemon = object.__new__(RazerDaemon)
        self.daemon._razer_devices = DeviceCollection()
        self.daemon.logger = Mock()
        self.daemon.device_added = Mock()
        self.device = Mock()

    def test_missing_serial_releases_unregistered_candidate(self):
        self.device.get_serial.return_value = ''
        self.assertFalse(self.daemon._register_device('id', self.device))
        self.device.close.assert_called_once_with()
        self.device.remove_from_connection.assert_called_once_with()
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.daemon.device_added.assert_not_called()

    def test_serial_read_error_releases_candidate_before_propagating(self):
        self.device.get_serial.side_effect = OSError('gone')
        with self.assertRaisesRegex(OSError, 'gone'):
            self.daemon._register_device('id', self.device)
        self.device.close.assert_called_once_with()
        self.device.remove_from_connection.assert_called_once_with()

    def test_registration_error_does_not_leak_candidate(self):
        self.device.get_serial.return_value = 'SERIAL'
        self.device.register_parent.side_effect = RuntimeError('registration failed')
        with self.assertRaisesRegex(RuntimeError, 'registration failed'):
            self.daemon._register_device('id', self.device)
        self.device.close.assert_called_once_with()
        self.device.remove_from_connection.assert_called_once_with()
        self.assertEqual(len(self.daemon._razer_devices), 0)

    def test_cleanup_error_cannot_hide_original_registration_failure(self):
        self.device.get_serial.side_effect = ValueError('bad serial')
        self.device.close.side_effect = OSError('close failed')
        with self.assertRaisesRegex(ValueError, 'bad serial'):
            self.daemon._register_device('id', self.device)
        self.device.remove_from_connection.assert_called_once_with()
