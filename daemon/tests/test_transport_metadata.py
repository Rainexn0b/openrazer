# SPDX-License-Identifier: GPL-2.0-or-later

import unittest

import dbus

from openrazer.client.transport import parse_transport_info
from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
from openrazer_daemon.misc.transport import naga_transport_info, naga_transport_info_dbus


class TransportMetadataTest(unittest.TestCase):
    def test_selected_routes_roundtrip_through_real_dbus_variant_marshalling(self):
        for physical_pid, device_pid in ((0x00E7, 0x00E7), (0x00E8, 0x00E8), (0x00A4, 0x00E8)):
            with self.subTest(physical_pid=physical_pid):
                physical = f'0003:1532:{physical_pid:04X}.0001'
                route = DeviceRoute(physical, physical) if physical_pid != 0x00A4 else DeviceRoute(physical + '/slot1', physical, 'DOCK123', 1)
                identity = DeviceIdentity(route, 'NAGA123', (1 << 64) - 1)
                native = naga_transport_info(identity, 0x1532, physical_pid, device_pid)
                encoded = naga_transport_info_dbus(identity, 0x1532, physical_pid, device_pid)
                message = dbus.lowlevel.SignalMessage('/test', 'test.transport', 'Changed')
                message.append(encoded, signature='a{sv}')
                wire = message.get_args_list()[0]
                self.assertIs(type(wire['schema_version']), dbus.UInt32)
                self.assertIs(type(wire['generation']), dbus.UInt64)
                self.assertIs(type(wire['slot']), dbus.Byte)
                self.assertIs(type(wire['physical_pid']), dbus.UInt16)
                self.assertIs(type(wire['remapping_supported']), dbus.Boolean)
                self.assertEqual(parse_transport_info(wire, 'NAGA123', (0x1532, physical_pid)), native)
                if physical_pid == 0x00A4:
                    self.assertEqual(native['physical_pid'], 0x00A4)
                    self.assertEqual(native['device_pid'], 0x00E8)
                    self.assertFalse(native['device_mode_control'])
                    self.assertFalse(native['remapping_supported'])

    def test_unsupported_or_invalid_registration_rejected(self):
        physical = '0003:1532:00A4.0001'
        direct = DeviceRoute(physical, physical)
        child = DeviceRoute(physical + '/slot1', physical, 'DOCK123', 1)
        cases = [(DeviceIdentity(direct, 'NAGA123', 1), 0x1532, 0x00A4, 0x00E8),
                 (DeviceIdentity(child, 'NAGA123', 1), 0x1532, 0x00A4, 0x00E7),
                 (DeviceIdentity(child, 'NAGA123', 1), 0x1234, 0x00A4, 0x00E8),
                 (DeviceIdentity(child, 'NAGA123', 1), 0x1532, 0x00E8, 0x00E8),
                 (DeviceIdentity(child, 'NAGA123', 0), 0x1532, 0x00A4, 0x00E8),
                 (DeviceIdentity(child, 'NAGA123', True), 0x1532, 0x00A4, 0x00E8),
                 (DeviceIdentity(child, 'bad_serial', 1), 0x1532, 0x00A4, 0x00E8),
                 (DeviceIdentity(DeviceRoute(physical + '/slot2', physical, 'DOCK123', 2), 'NAGA123', 1), 0x1532, 0x00A4, 0x00E8),
                 (DeviceIdentity(DeviceRoute(physical + '/slot1', physical, 'NAGA123', 1), 'NAGA123', 1), 0x1532, 0x00A4, 0x00E8)]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(ValueError):
                naga_transport_info_dbus(*args)
