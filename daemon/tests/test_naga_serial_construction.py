# SPDX-License-Identifier: GPL-2.0-or-later

"""Real registry Naga construction and daemon admission with fake sysfs only."""

import configparser
from contextlib import ExitStack
import errno
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.hardware.device_base import DeviceNotReadyError, RazerDevice
from openrazer_daemon.hardware.mouse import RazerNagaV3ProWired, RazerNagaV3ProWireless
from openrazer_daemon.misc.device_lifecycle import release_device


class NagaSerialConstructionTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='naga-serial-')))
        self.daemon = object.__new__(RazerDaemon)
        self.daemon._razer_devices = DeviceCollection()
        self.daemon._init_device_lifecycle()
        self.daemon._config = configparser.ConfigParser()
        self.daemon._config.read_dict({'Startup': {'restore_persistence': 'false'}})
        self.daemon._persistence = configparser.ConfigParser()
        self.daemon._test_dir = str(self.root)
        self.daemon._unknown_serial_counter = {}
        self.daemon._device_classes = [RazerNagaV3ProWired, RazerNagaV3ProWireless]
        self.daemon.logger = Mock()
        self.daemon.device_added = Mock()
        self.daemon.device_removed = Mock()
        self.devices = []
        self.addCleanup(self.release_devices)
        self.mode = self.stack.enter_context(patch.object(RazerDevice, 'set_device_mode', autospec=True))
        self.effect = self.stack.enter_context(patch('openrazer_daemon.hardware.device_base.effect_sync.EffectSync'))
        self.battery = self.stack.enter_context(patch.object(RazerDevice, '_init_battery_manager'))
        self.monitor = self.stack.enter_context(patch('openrazer_daemon.hardware.mouse.mouse_monitor.MouseMonitor'))
        self.monitor.return_value.ident = None
        self.publish = self.stack.enter_context(patch.object(DBusService, '_publish_dbus'))
        self.unpublish = self.stack.enter_context(patch.object(DBusService, '_unpublish_dbus'))
        self.methods = self.stack.enter_context(patch.object(DBusService, 'add_dbus_method'))
        self.restores = [self.stack.enter_context(patch.object(RazerDevice, name, autospec=True))
                         for name in ('restore_dpi_poll_rate', 'restore_brightness', 'restore_effect')]
        self.stack.enter_context(patch('openrazer_daemon.hardware.device_base.time.sleep'))
        self.timer = self.stack.enter_context(patch('openrazer_daemon.daemon.threading.Timer'))

    def release_devices(self):
        for device in self.devices:
            self.assertTrue(release_device(device, rollback=True))

    def event(self, cls, serial, number=1):
        name = f'0003:1532:{cls.USB_PID:04X}.{number:04X}'
        path = self.root / name
        path.mkdir(exist_ok=True)
        (path / 'device_serial').write_text(serial)
        (path / 'device_type').write_text('Razer Naga V3 Pro\n')
        return SimpleNamespace(sys_name=name, sys_path=str(path))

    def construct(self, cls, event):
        epoch = self.daemon._lifecycle.observe(event)
        device = self.daemon._construct_device(cls, event.sys_path, 0, [], epoch)
        self.devices.append(device)
        return device, epoch

    def assert_no_side_effects(self):
        for mock in (self.mode, self.effect, self.battery, self.monitor, self.publish, self.unpublish, self.methods, *self.restores):
            mock.assert_not_called()

    def test_bad_wired_serials_never_reach_mode_resources_or_publication(self):
        for value in ('\n', 'bad-serial\n', 'lowercase\n', 'UNKNOWN_153200E7_0000\n',
                      'A' * 23 + '\n', '\u0661\n', 'A\x00B\n'):
            with self.subTest(value=value):
                event = self.event(RazerNagaV3ProWired, value)
                with self.assertRaises(DeviceNotReadyError) as caught:
                    self.construct(RazerNagaV3ProWired, event)
                self.assertEqual(caught.exception.errno, errno.EAGAIN)
                self.assert_no_side_effects()
                self.assertEqual(self.daemon._lifecycle.claims, {})
                self.assertEqual(self.daemon._lifecycle.quarantined, {})
                self.assertEqual(len(self.daemon._razer_devices), 0)

    def test_overlong_and_unicode_wireless_serials_pass_old_readiness_but_not_guard(self):
        for value in ('A' * 23 + '\n', '\u0661\n'):
            with self.subTest(value=value):
                event = self.event(RazerNagaV3ProWireless, value)
                with self.assertRaises(DeviceNotReadyError) as caught:
                    self.construct(RazerNagaV3ProWireless, event)
                self.assertEqual(caught.exception.errno, errno.EAGAIN)
                self.assert_no_side_effects()
                self.assertEqual(self.daemon._lifecycle.claims, {})

    def test_valid_serials_keep_real_mode_resource_and_reservation_order(self):
        for cls in (RazerNagaV3ProWired, RazerNagaV3ProWireless):
            for index, serial in enumerate(('A', 'SN000001', 'A' * 22), start=1):
                with self.subTest(cls=cls, serial=serial):
                    event = self.event(cls, serial + '\n', index)
                    observed_claims = []
                    self.mode.side_effect = lambda *_: observed_claims.append(dict(self.daemon._lifecycle.claims))
                    device, epoch = self.construct(cls, event)
                    self.assertEqual(device.serial, serial)
                    self.assertIs(observed_claims[0][serial], epoch)
                    self.assertEqual(self.mode.call_args.args, (device, 3, 0))
                    self.effect.assert_called()
                    self.battery.assert_called()
                    self.publish.assert_not_called()
                    self.assertTrue(release_device(device, rollback=True))
                    self.devices.remove(device)
                    self.daemon._lifecycle.release_claim(epoch)

    def test_duplicate_real_routes_are_rejected_before_mode_in_both_orders(self):
        for first, second in ((RazerNagaV3ProWired, RazerNagaV3ProWireless),
                              (RazerNagaV3ProWireless, RazerNagaV3ProWired)):
            with self.subTest(first=first):
                event = self.event(first, 'SN000001\n')
                device, epoch = self.construct(first, event)
                self.assertTrue(self.daemon._register_device(event.sys_name, device, epoch=epoch))
                identity = self.daemon._razer_devices['SN000001'].identity
                for mock in (self.mode, self.effect, self.battery, self.monitor, self.publish, self.unpublish, self.methods, *self.restores):
                    mock.reset_mock()
                with self.assertRaises(DeviceNotReadyError) as caught:
                    self.construct(second, self.event(second, 'SN000001\n'))
                self.assertEqual(caught.exception.errno, errno.EBUSY)
                self.assert_no_side_effects()
                self.assertTrue(self.daemon._razer_devices.is_current(identity))
                self.assertIs(self.daemon._lifecycle.claims['SN000001'], epoch)
                del self.daemon._razer_devices[event.sys_name]
                self.assertTrue(release_device(device, rollback=True))
                self.devices.remove(device)
                self.daemon._lifecycle.release_claim(epoch)

    def test_real_hotplug_retries_bad_serial_then_registers_after_correction(self):
        event = self.event(RazerNagaV3ProWired, 'bad-serial\n')
        self.assertFalse(self.daemon._add_device(event))
        self.assert_no_side_effects()
        self.assertEqual(self.daemon._lifecycle.claims, {})
        self.assertIn(event.sys_name, self.daemon._pending_device_retries)
        self.timer.return_value.start.assert_called_once_with()
        (Path(event.sys_path) / 'device_serial').write_text('SN000001\n')
        callback = self.timer.call_args.args[1]
        callback(*self.timer.call_args.kwargs['args'])
        self.assertEqual(self.daemon._razer_devices.serials(), ['SN000001'])
        self.devices.append(self.daemon._razer_devices['SN000001'].dbus)
        self.assertEqual(self.daemon._pending_device_retries, {})
        self.daemon.device_added.assert_called_once_with()

    def test_retired_route_cannot_retry_or_publish_after_invalid_serial(self):
        event = self.event(RazerNagaV3ProWireless, 'A' * 23 + '\n')
        self.assertFalse(self.daemon._add_device(event))
        callback, args = self.timer.call_args.args[1], self.timer.call_args.kwargs['args']
        self.daemon._remove_device(event)
        (Path(event.sys_path) / 'device_serial').write_text('SN000001\n')
        callback(*args)
        self.assert_no_side_effects()
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.assertEqual(self.daemon._pending_device_retries, {})
        self.assertEqual(self.daemon._lifecycle.claims, {})

    def test_unpublished_serial_claim_also_blocks_a_real_duplicate(self):
        first = self.event(RazerNagaV3ProWired, 'SN000001\n')
        _, epoch = self.construct(RazerNagaV3ProWired, first)
        for mock in (self.mode, self.effect, self.battery, self.monitor, self.publish, self.unpublish, self.methods, *self.restores):
            mock.reset_mock()
        with self.assertRaises(DeviceNotReadyError) as caught:
            self.construct(RazerNagaV3ProWireless, self.event(RazerNagaV3ProWireless, 'SN000001\n'))
        self.assertEqual(caught.exception.errno, errno.EBUSY)
        self.assert_no_side_effects()
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.assertIs(self.daemon._lifecycle.claims['SN000001'], epoch)

    def test_distinct_serials_register_without_displacing_each_other(self):
        identities = []
        for cls, serial in ((RazerNagaV3ProWired, 'SN000001'), (RazerNagaV3ProWireless, 'SN000002')):
            event = self.event(cls, serial + '\n')
            device, epoch = self.construct(cls, event)
            self.assertTrue(self.daemon._register_device(event.sys_name, device, epoch=epoch))
            identities.append(self.daemon._razer_devices[serial].identity)
        self.assertEqual(len(self.daemon._razer_devices), 2)
        self.assertTrue(all(self.daemon._razer_devices.is_current(identity) for identity in identities))

    def test_epoch_free_owned_construction_cannot_bypass_serial_check(self):
        event = self.event(RazerNagaV3ProWired, 'bad-serial\n')
        with self.assertRaises(DeviceNotReadyError) as caught:
            self.daemon._construct_device(RazerNagaV3ProWired, event.sys_path, 0, [])
        self.assertEqual(caught.exception.errno, errno.EAGAIN)
        self.assert_no_side_effects()

    def test_firmware_mode_config_does_not_authorize_an_untrusted_identity(self):
        self.daemon._config.read_dict({'Device:UNKNOWN_153200E7_0000': {'driver_mode': 'false'}})
        with self.assertRaises(DeviceNotReadyError):
            self.construct(RazerNagaV3ProWired, self.event(RazerNagaV3ProWired, 'bad-serial\n'))
        self.assert_no_side_effects()

    def test_other_profiles_keep_generated_serials(self):
        class OtherProfile(RazerDevice):
            USB_VID = 0x1532
            USB_PID = 0x00A7

        device, epoch = self.construct(OtherProfile, self.event(OtherProfile, 'bad-serial\n'))
        self.assertEqual(device.serial, 'UNKNOWN_153200A7_0000')
        self.assertIs(self.daemon._lifecycle.claims[device.serial], epoch)
        self.mode.assert_not_called()
