# SPDX-License-Identifier: GPL-2.0-or-later

"""Strict native state parsing and explicit generation-bound client requests."""

import unittest
from unittest.mock import Mock, patch

import dbus

from openrazer.client import devices
from openrazer.client.devices.mice import RazerMouse
from openrazer.client.dock_settings import DockSettingsClient, parse_setting_state
from pylib.tests.test_transport_info import info


def sample():
    return {'schema_version': 1, 'serial': 'NAGA123', 'generation': 123, 'setting': 'mouse_poll_rate',
            'has_requested': True, 'requested': [8000], 'revision': 1, 'has_observed': True, 'observed': [8000],
            'observation_status': 'confirmed', 'pending': False, 'requested_persisted': True}


class DockSettingsClientTest(unittest.TestCase):
    def parse(self, value):
        return parse_setting_state(value, 'NAGA123', 123, 'mouse_poll_rate')

    def test_native_state_is_fresh_and_preserves_requested_observed_distinction(self):
        value = sample()
        value.update(observed=[1000], observation_status='observed', pending=True)
        parsed = self.parse(value)
        self.assertEqual(parsed['requested'], (8000,))
        self.assertEqual(parsed['observed'], (1000,))
        self.assertTrue(parsed['pending'])
        self.assertTrue(parsed['requested_persisted'])
        parsed['generation'] = 999
        self.assertEqual(self.parse(value)['generation'], 123)

    def test_correct_variant_widths_parse_to_native_types(self):
        wire = {key: dbus.String(value) if type(value) is str else dbus.Boolean(value) if type(value) is bool else value
                for key, value in sample().items()}
        wire['schema_version'] = dbus.UInt32(1)
        wire['generation'], wire['revision'] = dbus.UInt64(123), dbus.UInt64(1)
        wire['requested'] = dbus.Array([dbus.UInt16(8000)], signature='q')
        wire['observed'] = dbus.Array([dbus.UInt16(8000)], signature='q')
        parsed = self.parse(dbus.Dictionary(wire, signature='sv'))
        self.assertIs(type(parsed['generation']), int)
        self.assertIs(type(parsed['pending']), bool)
        self.assertIs(type(parsed['requested']), tuple)
        self.assertIs(type(parsed['requested'][0]), int)

    def test_unknown_and_absent_values_are_none_not_zero_defaults(self):
        value = sample()
        value.update(has_requested=False, requested=[], revision=0, has_observed=False, observed=[], observation_status='unknown', pending=False, requested_persisted=False)
        parsed = self.parse(value)
        self.assertIsNone(parsed['requested'])
        self.assertIsNone(parsed['revision'])
        self.assertIsNone(parsed['observed'])
        for key in ('requested', 'observed'):
            with self.assertRaises(ValueError):
                self.parse({**value, key: dbus.Array([], signature='i')})

    def test_lighting_ack_is_never_an_observed_visual_value(self):
        value = sample()
        value.update(setting='mouse_lighting', requested=[0, 1, 1, 2, 3], has_observed=False, observed=[], observation_status='acknowledged')
        parsed = parse_setting_state(value, 'NAGA123', 123, 'mouse_lighting')
        self.assertIsNone(parsed['observed'])
        self.assertEqual(parsed['observation_status'], 'acknowledged')
        value.update(has_observed=True, observed=[0, 1, 1, 2, 3], observation_status='confirmed')
        with self.assertRaises(ValueError):
            parse_setting_state(value, 'NAGA123', 123, 'mouse_lighting')

    def test_missing_extra_wrong_types_and_variant_widths_fail_closed(self):
        for key in sample():
            missing = sample()
            del missing[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.parse(missing)
        invalid = [('extra', 1), ('generation', True), ('generation', dbus.UInt32(123)), ('revision', dbus.Int64(1)),
                   ('schema_version', dbus.UInt64(1)), ('pending', 1), ('requested', [dbus.Int32(8000)]),
                   ('requested', [True]), ('serial', b'NAGA123'), ('has_observed', 'true'), ('observed', [3000])]
        for key, value in invalid:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.parse({**sample(), key: value})

    def test_inconsistent_generation_intent_and_observation_flags_are_rejected(self):
        invalid = [{'generation': 124}, {'schema_version': 2}, {'serial': 'OTHER'}, {'setting': 'mouse_dpi'},
                   {'has_requested': False}, {'revision': 0}, {'has_observed': False}, {'observed': [1000]},
                   {'observation_status': 'acknowledged'}, {'observation_status': 'unknown'}, {'observation_status': 'invented'}]
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.parse({**sample(), **change})

    def test_client_never_coerces_bad_requests_or_queries_a_default_setting(self):
        interface = Mock()
        with patch('openrazer.client.dock_settings._dbus.Interface', return_value=interface):
            client = DockSettingsClient(Mock(), 'NAGA123', 123)
        for setting, values in [('mouse_poll_rate', (3000,)), ('mouse_dpi', (True, 800)), ('mouse_dpi', (50001, 800)),
                                ('mouse_scroll_mode', (3,)), ('mouse_lighting', (0, 7, 1)), ('mouse_poll_rate', [8000])]:
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                client.write(setting, values)
        for method in (client.read, client.restore, client.state):
            with self.assertRaises(ValueError):
                method('guess-a-setting')
        self.assertEqual(interface.mock_calls, [])

    def test_every_request_carries_bound_generation_and_response_is_rechecked(self):
        interface = Mock()
        for name in ('readSetting', 'writeSetting', 'restoreSetting', 'getSettingState'):
            getattr(interface, name).return_value = sample()
        with patch('openrazer.client.dock_settings._dbus.Interface', return_value=interface):
            client = DockSettingsClient(Mock(), 'NAGA123', 123)
        client.read('mouse_poll_rate')
        client.write('mouse_poll_rate', (8000,))
        client.restore('mouse_poll_rate')
        client.state('mouse_poll_rate')
        self.assertTrue(all(call.args[0] == dbus.UInt64(123) for call in interface.mock_calls))
        interface.getSettingState.return_value = {**sample(), 'generation': 124}
        with self.assertRaises(ValueError):
            client.state('mouse_poll_rate')
        with self.assertRaises(AttributeError):
            client.generation = 124

    def test_only_complete_introspection_enables_explicit_handle(self):
        for count in range(5):
            device, interface, introspection = Mock(), Mock(), Mock()
            device.getDeviceName.return_value = 'Name is not authorization'
            device.getDeviceType.return_value = 'mouse'
            device.getDriverVersion.return_value = 'test'
            device.getVidPid.return_value = (0x1532, 0x00A4)
            device.hasMatrix.return_value = False
            device.getTransportInfo.return_value = info()
            methods = ('readSetting', 'writeSetting', 'restoreSetting', 'getSettingState')[:count]
            introspection.Introspect.return_value = ('<node><interface name="razer.device.misc"><method name="getTransportInfo"/></interface>'
                                                     '<interface name="razer.device.dock.settings">' + ''.join('<method name="' + name + '"/>' for name in methods) + '</interface></node>')
            interfaces = {'org.freedesktop.DBus.Introspectable': introspection, 'razer.device.misc': device,
                          'razer.device.lighting.brightness': Mock(), 'razer.device.dock.settings': interface}
            with patch.object(devices._dbus, 'SessionBus'), patch.object(devices._dbus, 'Interface', side_effect=lambda _proxy, name: interfaces[name]), patch.object(devices, '_RazerFX'):
                mouse = RazerMouse('NAGA123')
                device.getTransportInfo.assert_not_called()
                self.assertEqual(mouse.has('dock_settings'), count == 4)
                if count == 4:
                    handle = mouse.dock_settings
                    self.assertEqual(handle.generation, 123)
                else:
                    with self.assertRaises(NotImplementedError):
                        _ = mouse.dock_settings
                    device.getTransportInfo.assert_not_called()

    def test_unknown_schema_is_rejected_before_first_write_or_restore(self):
        for method, args in (('write', ('mouse_poll_rate', (8000,))), ('restore', ('mouse_poll_rate',))):
            interface = Mock()
            interface.getSettingState.return_value = {**sample(), 'schema_version': 2}
            with patch('openrazer.client.dock_settings._dbus.Interface', return_value=interface):
                client = DockSettingsClient(Mock(), 'NAGA123', 123)
            with self.assertRaises(ValueError):
                getattr(client, method)(*args)
            interface.writeSetting.assert_not_called()
            interface.restoreSetting.assert_not_called()
