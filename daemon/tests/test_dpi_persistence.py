# SPDX-License-Identifier: GPL-2.0-or-later

"""Selecting a DPI stage must preserve only successfully applied restart state."""

import configparser
import io
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open, patch

import dbus

from openrazer_daemon.dbus_services.dbus_methods import mamba
from openrazer_daemon.hardware.device_base import RazerDevice


class DpiPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.saved = {}
        self.device = SimpleNamespace(
            logger=Mock(), dpi=[800, 800], DPI_MAX=50000,
            get_driver_path=Mock(return_value='/fake/dpi_stages'),
            set_persistence=Mock(side_effect=lambda zone, key, value: self.saved.update({key: str(value)})),
        )
        self.stages = ((400, 500), (50000, 49999))

    def assert_unchanged(self):
        self.assertEqual(self.device.dpi, [800, 800])
        self.assertEqual(self.saved, {})
        self.device.set_persistence.assert_not_called()

    def test_successful_stage_selection_updates_restart_dpi_after_write(self):
        def write(payload):
            self.assert_unchanged()
            self.assertEqual(payload, b'\x02' + struct.pack('>HHHH', 400, 500, 50000, 49999))
            return len(payload)

        driver_open = mock_open()
        driver_open.return_value.write.side_effect = write
        with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', driver_open):
            mamba.set_dpi_stages(self.device, dbus.Byte(2), self.stages)
        driver_open.assert_called_once_with('/fake/dpi_stages', 'wb')
        self.assertEqual(self.device.dpi, [50000, 49999])
        self.assertEqual(self.saved, {'dpi_x': '50000', 'dpi_y': '49999'})

    def test_selected_dpi_survives_persistence_roundtrip_and_restore(self):
        with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', mock_open()):
            mamba.set_dpi_stages(self.device, 1, self.stages)
        persistence = configparser.ConfigParser()
        persistence['mouse'] = self.saved
        serialized = io.StringIO()
        persistence.write(serialized)
        restored = configparser.ConfigParser()
        restored.read_string(serialized.getvalue())
        self.device.dpi = [int(restored['mouse'][key]) for key in ('dpi_x', 'dpi_y')]
        self.device.setDPI = Mock()
        RazerDevice.restore_dpi_poll_rate(self.device)
        self.device.setDPI.assert_called_once_with(400, 500)

    def test_open_failure_does_not_change_saved_dpi(self):
        with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', side_effect=OSError('unavailable')):
            with self.assertRaises(OSError):
                mamba.set_dpi_stages(self.device, 2, self.stages)
        self.assert_unchanged()

    def test_rejected_write_does_not_change_saved_dpi(self):
        driver_open = mock_open()
        driver_open.return_value.write.side_effect = OSError('RF busy')
        with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', driver_open):
            with self.assertRaises(OSError):
                mamba.set_dpi_stages(self.device, 2, self.stages)
        self.assert_unchanged()

    def test_close_failure_does_not_change_saved_dpi(self):
        driver_open = mock_open()
        driver_open.return_value.__exit__.side_effect = OSError('flush failed')
        with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', driver_open):
            with self.assertRaises(OSError):
                mamba.set_dpi_stages(self.device, 2, self.stages)
        self.assert_unchanged()

    def test_invalid_payload_is_rejected_before_open_or_persistence(self):
        for active, stages in ((256, self.stages), (1, ((65536, 100),)), (1, ((100, -1),))):
            with self.subTest(active=active, stages=stages):
                with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open') as driver_open:
                    with self.assertRaises(struct.error):
                        mamba.set_dpi_stages(self.device, active, stages)
                driver_open.assert_not_called()
                self.assert_unchanged()

    def test_unselected_or_out_of_range_stage_does_not_guess_a_saved_dpi(self):
        for active in (0, 3):
            with self.subTest(active=active):
                with patch('openrazer_daemon.dbus_services.dbus_methods.mamba.open', mock_open()):
                    mamba.set_dpi_stages(self.device, active, self.stages)
                self.assert_unchanged()

    def test_endpoint_signature_is_unchanged(self):
        self.assertEqual(mamba.set_dpi_stages.interface, 'razer.device.dpi')
        self.assertEqual(mamba.set_dpi_stages.name, 'setDPIStages')
        self.assertEqual(mamba.set_dpi_stages.in_sig, 'ya(qq)')
        self.assertIsNone(mamba.set_dpi_stages.out_sig)


if __name__ == '__main__':
    unittest.main()
