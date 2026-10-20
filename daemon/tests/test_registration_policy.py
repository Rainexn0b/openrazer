# SPDX-License-Identifier: GPL-2.0-or-later

import unittest
from unittest.mock import Mock, call, patch

from openrazer_daemon.misc.device_lifecycle import read_registration_serial


class RegistrationPolicyTest(unittest.TestCase):
    @patch('openrazer_daemon.misc.device_lifecycle.time.sleep')
    def test_startup_retries_serial_without_changing_the_existing_delays(self, sleep):
        device = Mock()
        device.get_serial.side_effect = ['', '', 'SERIAL']
        self.assertEqual(read_registration_serial(device, 3, 0.1), 'SERIAL')
        self.assertEqual(device.get_serial.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(0.1), call(0.1)])

    @patch('openrazer_daemon.misc.device_lifecycle.time.sleep')
    def test_exhausted_startup_keeps_its_last_empty_read_delay(self, sleep):
        device = Mock()
        device.get_serial.return_value = ''
        self.assertEqual(read_registration_serial(device, 3, 0.1), '')
        self.assertEqual(device.get_serial.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(0.1)] * 3)

    @patch('openrazer_daemon.misc.device_lifecycle.time.sleep')
    def test_hotplug_does_not_add_a_serial_retry_or_delay(self, sleep):
        device = Mock()
        device.get_serial.return_value = ''
        self.assertEqual(read_registration_serial(device), '')
        device.get_serial.assert_called_once_with()
        sleep.assert_not_called()
