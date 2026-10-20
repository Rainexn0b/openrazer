# SPDX-License-Identifier: GPL-2.0-or-later

import configparser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.hardware.device_base import DeviceNotReadyError, RazerDevice
from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless
from openrazer_daemon.misc.device_lifecycle import DiscoveryGeneration, construct_device, own_cleanup, release_device


class RetainedDevice(RazerDevice):
    USB_VID = 0x1532
    USB_PID = 0x00E8
    instance = None

    def __init__(self, *args, **kwargs):
        type(self).instance = self
        super().__init__(*args, **kwargs)


class ConstructionResourcesTest(unittest.TestCase):
    def test_rollback_runs_in_reverse_order_even_when_a_cleanup_fails(self):
        trace = []

        class FailedDevice(RazerDevice):
            def __init__(self):
                self.logger = Mock()
                self._is_closed = False
                own_cleanup(self, lambda: trace.append('first'))

                def fail():
                    trace.append('second')
                    raise OSError('cleanup failure')

                own_cleanup(self, fail)
                own_cleanup(self, lambda: trace.append('third'))
                raise DeviceNotReadyError('original failure')

            def close(self):
                if not self._is_closed:
                    raise AssertionError('Partial rollback must not use normal close')

        with self.assertRaisesRegex(DeviceNotReadyError, 'original failure'):
            construct_device(FailedDevice)
        self.assertEqual(trace, ['third', 'second', 'first'])

    def make_kwargs(self, temporary):
        Path(temporary, 'device_serial').write_text('SERIAL')
        config = configparser.ConfigParser()
        config['Startup'] = {'restore_persistence': 'false'}
        persistence = configparser.ConfigParser()
        persistence.status = {'changed': False}
        return dict(device_path=temporary, device_number=0, config=config, persistence=persistence,
                    testing=True, additional_interfaces=[], additional_methods=[], unknown_serial_counter={})

    def test_successful_constructor_does_not_connect_or_publish_before_registration(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('openrazer_daemon.dbus_services.service.dbus.SessionBus') as bus:
                device = construct_device(RetainedDevice, **self.make_kwargs(temporary))
                try:
                    bus.assert_not_called()
                    self.assertEqual(device._locations, [])
                    self.assertEqual(device.serial, 'SERIAL')
                finally:
                    release_device(device, rollback=True)
                self.assertTrue(device._is_closed)

    def test_base_restore_failure_rolls_back_effects_and_dbus_without_hardware_close(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('openrazer_daemon.hardware.device_base.effect_sync.EffectSync') as effect:
                with patch.object(DBusService, '_unpublish_dbus') as unpublish:
                    with patch.object(RazerDevice, 'close') as close:
                        with patch.object(RazerDevice, 'restore_brightness', side_effect=OSError('restore failed')):
                            with self.assertRaisesRegex(OSError, 'restore failed'):
                                construct_device(RetainedDevice, **self.make_kwargs(temporary))
                        close.assert_not_called()
                    self.assertTrue(RetainedDevice.instance._is_closed)
                    effect.return_value.close.assert_called_once_with()
                    unpublish.assert_called_once_with()

    def test_naga_monitor_start_failure_is_drained_before_base_resources(self):
        trace = []
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(RazerDevice, 'set_device_mode'):
                with patch('openrazer_daemon.hardware.device_base.effect_sync.EffectSync') as effect:
                    effect.return_value.close.side_effect = lambda: trace.append('effects')
                    with patch.object(RazerDevice, '_init_battery_manager'):
                        with patch('openrazer_daemon.hardware.mouse.mouse_monitor.MouseMonitor') as monitor:
                            monitor.return_value.ident = None
                            monitor.return_value.start.side_effect = RuntimeError('start failed')
                            with self.assertRaisesRegex(RuntimeError, 'start failed'):
                                construct_device(RazerNagaV3ProWireless, **self.make_kwargs(temporary))
                            self.assertTrue(monitor.return_value.shutdown)
                            monitor.return_value.join.assert_not_called()
                            effect.return_value.close.assert_called_once_with()
        self.assertEqual(trace, ['effects'])

    def test_serial_claim_is_checked_before_mode_writes_or_background_resources(self):
        class DriverDevice(RetainedDevice):
            DRIVER_MODE = True

        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(RazerDevice, 'set_device_mode') as mode:
                with patch('openrazer_daemon.hardware.device_base.effect_sync.EffectSync') as effects:
                    claim = Mock(side_effect=DeviceNotReadyError('serial owned'))
                    with self.assertRaisesRegex(DeviceNotReadyError, 'serial owned'):
                        construct_device(DriverDevice, reserve_serial=claim, **self.make_kwargs(temporary))
                    claim.assert_called_once_with('SERIAL')
                    mode.assert_not_called()
                    effects.assert_not_called()

    def test_cancelled_constructor_cannot_issue_next_mode_write(self):
        class DriverDevice(RetainedDevice):
            DRIVER_MODE = True

        with tempfile.TemporaryDirectory() as temporary:
            mode = Path(temporary) / 'device_mode'
            mode.write_bytes(b'\x00\x00')
            epoch = DiscoveryGeneration('id', temporary, 1)
            with self.assertRaises(OSError):
                construct_device(DriverDevice, epoch=epoch, reserve_serial=lambda serial: epoch.cancelled.set(),
                                 **self.make_kwargs(temporary))
            self.assertEqual(mode.read_bytes(), b'\x00\x00')
