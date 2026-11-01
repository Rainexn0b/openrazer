# SPDX-License-Identifier: GPL-2.0-or-later

"""Installed fix3 serial policy composed with the dock lifecycle, without I/O."""

import errno
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from openrazer_daemon.hardware.device_base import DeviceNotReadyError
from openrazer_daemon.misc.serial_identity import guard_serial_reservation, is_trustworthy_naga_serial


class SerialIdentityTest(unittest.TestCase):
    def test_preserves_fix3_serial_policy(self):
        for serial in ('A', '0', 'SN000001', 'A' * 22):
            with self.subTest(serial=serial):
                self.assertTrue(is_trustworthy_naga_serial(serial))
        for serial in ('', None, 123, b'SERIAL', 'UNKNOWN_153200E8_0000', 'lowercase',
                       'BAD-SERIAL', 'A' * 23, 'A\n', ' A', 'A_B', '\u0661'):
            with self.subTest(serial=serial):
                self.assertFalse(is_trustworthy_naga_serial(serial))

    def test_naga_guard_precedes_reservation_and_has_no_sensitive_error(self):
        for pid in (0x00E7, 0x00E8):
            reservation = Mock()
            guard = guard_serial_reservation(SimpleNamespace(USB_VID=0x1532, USB_PID=pid), reservation)
            for serial in ('', None, 'UNKNOWN_153200E8_0000', 'bad-serial', 'A' * 23):
                with self.subTest(pid=pid, serial=serial):
                    with self.assertRaises(DeviceNotReadyError) as caught:
                        guard(serial)
                    self.assertEqual(caught.exception.errno, errno.EAGAIN)
                    self.assertEqual(caught.exception.strerror, 'Device serial not ready')
            reservation.assert_not_called()
            guard('SN000001')
            reservation.assert_called_once_with('SN000001')

    def test_no_reservation_still_checks_naga_identity(self):
        guard = guard_serial_reservation(SimpleNamespace(USB_VID=0x1532, USB_PID=0x00E7), None)
        with self.assertRaises(DeviceNotReadyError):
            guard('UNKNOWN_153200E7_0000')
        self.assertIsNone(guard('SN000001'))

    def test_other_devices_retain_the_exact_existing_callback(self):
        for vid, pid in ((0x1532, 0x00A4), (0x1532, 0x00A7), (0xFFFF, 0x00E7),
                         (0x1532, '00E8'), ('1532', 0x00E7)):
            for reservation in (None, Mock()):
                with self.subTest(vid=vid, pid=pid, reservation=reservation):
                    self.assertIs(guard_serial_reservation(SimpleNamespace(USB_VID=vid, USB_PID=pid), reservation), reservation)

    def test_reservation_failure_is_not_replaced_or_retried(self):
        error = DeviceNotReadyError(errno.EBUSY, 'Device serial is already owned')
        reservation = Mock(side_effect=error)
        guard = guard_serial_reservation(SimpleNamespace(USB_VID=0x1532, USB_PID=0x00E8), reservation)
        with self.assertRaises(DeviceNotReadyError) as caught:
            guard('SN000001')
        self.assertIs(caught.exception, error)
        reservation.assert_called_once_with('SN000001')
