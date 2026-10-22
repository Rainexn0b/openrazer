# SPDX-License-Identifier: GPL-2.0-or-later

import typing
import unittest
from unittest.mock import Mock, patch

import dbus

from openrazer.client import devices
from openrazer.client.devices.mice import RazerMouse
from openrazer.client.transport import TransportInfo, parse_transport_info


def info(transport='mouse_dock_pro'):
    pid = {'wired': 0x00E7, 'hyperspeed': 0x00E8, 'mouse_dock_pro': 0x00A4}[transport]
    direct = transport != 'mouse_dock_pro'
    return {
        'schema_version': 1, 'transport': transport, 'physical_vid': 0x1532, 'physical_pid': pid,
        'device_vid': 0x1532, 'device_pid': pid if direct else 0x00E8,
        'serial': 'NAGA123', 'parent_serial': '' if direct else 'DOCK123', 'slot': 0 if direct else 1,
        'generation': 123, 'device_mode_control': direct, 'remapping_supported': direct,
    }


class TransportInfoTest(unittest.TestCase):
    def make_mouse(self, advertised=True, transport='mouse_dock_pro'):
        device = Mock()
        device.getDeviceName.return_value = 'Name is not identity'
        device.getDeviceType.return_value = 'mouse'
        device.getDriverVersion.return_value = 'test'
        metadata = info(transport)
        device.getVidPid.return_value = (0x1532, metadata['physical_pid'])
        device.hasMatrix.return_value = False
        device.getTransportInfo.return_value = metadata
        introspection = Mock()
        introspection.Introspect.return_value = ('<node><interface name="razer.device.misc">' +
                                                 ('<method name="getTransportInfo"/>' if advertised else '') + '</interface></node>')
        interfaces = {'org.freedesktop.DBus.Introspectable': introspection, 'razer.device.misc': device,
                      'razer.device.lighting.brightness': Mock()}
        with patch.object(devices._dbus, 'SessionBus'), \
                patch.object(devices._dbus, 'Interface', side_effect=lambda proxy, name: interfaces[name]), \
                patch.object(devices, '_RazerFX'):
            mouse = RazerMouse('NAGA123')
        return mouse, device

    def test_only_introspection_enables_property_and_no_automatic_query(self):
        mouse, device = self.make_mouse()
        self.assertTrue(mouse.has('transport_info'))
        self.assertTrue(mouse.capabilities['transport_info'])
        device.getTransportInfo.assert_not_called()
        self.assertEqual(mouse.transport_info, info())
        device.getTransportInfo.assert_called_once_with()
        self.assertEqual((int(mouse._vid), int(mouse._pid)), (0x1532, 0x00A4))
        self.assertEqual(typing.get_type_hints(RazerMouse.transport_info.fget)['return'], TransportInfo)

    def test_older_daemon_remains_unsupported_even_with_known_direct_pid(self):
        for transport in ('wired', 'hyperspeed', 'mouse_dock_pro'):
            mouse, device = self.make_mouse(False, transport)
            self.assertFalse(mouse.has('transport_info'))
            with self.assertRaises(NotImplementedError):
                _ = mouse.transport_info
            device.getTransportInfo.assert_not_called()

    def test_all_routes_parse_to_fresh_native_values_without_cache(self):
        types = {'schema_version': dbus.UInt32, 'slot': dbus.Byte, 'generation': dbus.UInt64,
                 'device_mode_control': dbus.Boolean, 'remapping_supported': dbus.Boolean}
        for name in ('physical_vid', 'physical_pid', 'device_vid', 'device_pid'):
            types[name] = dbus.UInt16
        for transport in ('wired', 'hyperspeed', 'mouse_dock_pro'):
            mouse, device = self.make_mouse(transport=transport)
            native = info(transport)
            device.getTransportInfo.return_value = dbus.Dictionary(
                {dbus.String(key): types.get(key, dbus.String)(value) for key, value in native.items()}, signature='sv')
            parsed = mouse.transport_info
            self.assertEqual(parsed, native)
            self.assertTrue(all(type(key) is str for key in parsed))
            for key, value in native.items():
                self.assertIs(type(parsed[key]), type(value))
            parsed['generation'] = 999
            self.assertEqual(mouse.transport_info['generation'], 123)
            device.getTransportInfo.return_value['generation'] = dbus.UInt64(124)
            self.assertEqual(mouse.transport_info['generation'], 124)

    def test_missing_extra_or_mistyped_fields_fail_closed(self):
        native = info()
        for key in native:
            missing = dict(native)
            del missing[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                parse_transport_info(missing, 'NAGA123', (0x1532, 0x00A4))
            invalid = (None, [], {}, 1.0, '1') if type(native[key]) is int else (None, [], {}, 1) if type(native[key]) is str else (None, 0, 1, 'False')
            for value in invalid:
                changed = {**native, key: value}
                with self.subTest(field=key, value=value), self.assertRaises(ValueError):
                    parse_transport_info(changed, 'NAGA123', (0x1532, 0x00A4))
        with self.assertRaises(ValueError):
            parse_transport_info({**native, 'future_field': True}, 'NAGA123', (0x1532, 0x00A4))
        for key in ('schema_version', 'physical_pid', 'slot', 'generation'):
            for value in (True, dbus.Boolean(True), dbus.Int32(1), dbus.String('1'), -1, 1 << 64):
                with self.subTest(field=key, value=value), self.assertRaises(ValueError):
                    parse_transport_info({**native, key: value}, 'NAGA123', (0x1532, 0x00A4))

    def test_unknown_version_or_inconsistent_identity_never_becomes_a_route(self):
        invalid = {'schema_version': (0, 2), 'transport': ('unknown', 'wired', 'hyperspeed'),
                   'physical_vid': (0, 0x1234), 'physical_pid': (0x00E8,), 'device_pid': (0x00A4, 0x00E7),
                   'device_vid': (0, 0x1234), 'serial': ('OTHER', '', 'A_B', 'a', 'A' * 23),
                   'parent_serial': ('', 'NAGA123', 'A_B'), 'slot': (0, 2), 'generation': (0,),
                   'device_mode_control': (True,), 'remapping_supported': (True,)}
        for key, values in invalid.items():
            for value in values:
                with self.subTest(field=key, value=value), self.assertRaises(ValueError):
                    parse_transport_info({**info(), key: value}, 'NAGA123', (0x1532, 0x00A4))
        with self.assertRaises(ValueError):
            parse_transport_info(info(), 'NAGA123', (0x1532, 0x00E8))
        for transport in ('wired', 'hyperspeed'):
            metadata = info(transport)
            for key, value in (('parent_serial', 'DOCK123'), ('slot', 1), ('device_pid', 0x00A4),
                               ('remapping_supported', False), ('device_mode_control', False)):
                with self.subTest(transport=transport, field=key), self.assertRaises(ValueError):
                    parse_transport_info({**metadata, key: value}, 'NAGA123', (0x1532, metadata['physical_pid']))

    def test_property_propagates_errors_without_guessing_or_retrying(self):
        mouse, device = self.make_mouse()
        device.getTransportInfo.side_effect = dbus.DBusException('Owner unavailable')
        with self.assertRaises(dbus.DBusException):
            _ = mouse.transport_info
        device.getTransportInfo.assert_called_once_with()
        with self.assertRaises(AttributeError):
            mouse.transport_info = info()
