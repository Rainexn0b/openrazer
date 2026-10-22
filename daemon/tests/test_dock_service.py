# SPDX-License-Identifier: GPL-2.0-or-later

import unittest
from unittest.mock import Mock

import dbus

from openrazer_daemon.dbus_services.dock import DockNagaService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
from openrazer_daemon.misc.dock_transport import DockTarget


class DockServiceTest(unittest.TestCase):
    def setUp(self):
        self.session = Mock(target=DockTarget(1, 2, 'NAGA123'))
        self.current = None
        self.service = DockNagaService(self.session, lambda: self.current, 'test')
        self.collection = DeviceCollection()
        self.route = DeviceRoute('0003:1532:00A4.0001/slot1', '0003:1532:00A4.0001', 'DOCK123', 1)

    def register(self):
        self.collection.add(self.route.device_id, 'NAGA123', self.service, route=self.route)
        self.current = self.collection['NAGA123'].identity

    def assert_dbus_error(self, name, callback, *args):
        with self.assertRaises(dbus.DBusException) as raised:
            callback(*args)
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.' + name)

    def test_deferred_object_and_metadata_never_query_the_session(self):
        self.assertEqual(list(self.service.locations), [])
        self.assert_dbus_error('NotReady', self.service.getTransportInfo)
        self.register()
        self.assertEqual(self.service.getSerial(), 'NAGA123')
        self.assertEqual(self.service.getDeviceType(), 'mouse')
        self.assertEqual(self.service.getVidPid(), [0x1532, 0x00A4])
        metadata = self.service.getTransportInfo()
        self.assertEqual(metadata['device_pid'], 0x00E8)
        self.assertFalse(metadata['device_mode_control'])
        self.assertFalse(metadata['remapping_supported'])
        self.assertFalse(self.service.hasDedicatedMacroKeys())
        self.assertFalse(self.service.hasMatrix())
        self.assertEqual(self.service.getDriverVersion(), 'test')
        self.assertEqual(list(self.service.locations), [])
        self.service.notify(('effect', 'ignored'))
        self.service.close()
        self.service.close()
        self.session.read.assert_not_called()
        self.session.write.assert_not_called()
        self.session.close.assert_not_called()  # Owned/drained by coordinator.

    def test_mouse_mode_is_unsupported_even_when_ready(self):
        self.register()
        self.assert_dbus_error('NotSupported', self.service.getDeviceMode)
        for mode in (0, 3):
            self.assert_dbus_error('NotSupported', self.service.setDeviceMode, mode, 0)
        self.session.read.assert_not_called()
        self.session.write.assert_not_called()

    def test_stale_equal_or_closed_registration_is_not_ready(self):
        self.register()
        identity = self.current
        self.current = DeviceIdentity(identity.route, identity.serial, identity.generation)
        self.assertEqual(self.current, identity)
        self.assert_dbus_error('NotReady', self.service.getTransportInfo)
        self.current = identity
        self.service.close()
        self.assert_dbus_error('NotReady', self.service.getSerial)
