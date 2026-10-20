# SPDX-License-Identifier: GPL-2.0-or-later

"""Shared settings and imported helpers are not physical discovery candidates."""

import sys
import types
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon import hardware
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.hardware import mouse


class HardwareRegistryTest(unittest.TestCase):
    def test_registry_is_sorted_unique_and_physical(self):
        classes = hardware.get_device_classes()
        self.assertEqual(len(classes), 276)
        self.assertEqual(classes, sorted(set(classes), key=lambda cls: cls.__name__))
        for cls in classes:
            self.assertTrue(issubclass(cls, RazerDevice))
            self.assertEqual(cls.DEVICE_ROLE, 'physical')

    def test_helpers_aliases_imports_abstract_profiles_and_children_are_excluded(self):
        module_name = 'openrazer_registry_fixture'
        module = types.ModuleType(module_name)

        def device(name, role='physical'):
            cls = type(name, (RazerDevice,), {'__module__': module_name, 'DEVICE_ROLE': role, 'USB_VID': 0x1532, 'USB_PID': 0x00E8})
            setattr(module, name, cls)
            return cls

        physical = device('Physical')
        module.Alias = physical
        device('Profile', 'profile')
        device('Child', 'logical')
        device('_Private')
        device('Abstract').__abstractmethods__ = frozenset({'unimplemented'})
        module.Imported = mouse.RazerNagaV3ProWired
        module.Helper = type('Helper', (), {'__module__': module_name})
        module.Error = OSError
        with patch.dict(sys.modules, {module_name: module}), patch.object(hardware, 'HARDWARE_MODULES', [module_name]):
            self.assertEqual(hardware.get_device_classes(), [physical])

    def test_naga_profile_has_settings_without_direct_transport_policy(self):
        profile = mouse._NagaV3ProProfile
        self.assertEqual(profile.DEVICE_ROLE, 'profile')
        self.assertFalse(profile.DRIVER_MODE)
        self.assertIsNone(profile.EVENT_FILE_REGEX)
        self.assertIs(profile.__init__, mouse.RazerNagaV2ProWired.__init__)
        self.assertNotIn(profile, hardware.get_device_classes())
        for cls in (mouse.RazerNagaV3ProWired, mouse.RazerNagaV3ProWireless):
            self.assertEqual(cls.METHODS, profile.METHODS)
            self.assertEqual(cls.DPI_MAX, 50000)
            self.assertEqual(cls.SCROLL_MODE_VERSION, 2)
            self.assertTrue(cls.DRIVER_MODE)
            self.assertNotIn('set_charge_colour', cls.METHODS)
            # Preserve the direct-route default, not the future dock rates.
            self.assertIsNone(cls.POLL_RATES)

    def test_capability_registration_is_repeatable(self):
        device = object.__new__(mouse.RazerNagaV3ProWired)
        device._is_closed = True
        device.logger = Mock()
        device.add_dbus_method = Mock()
        device.methods_internal = ['get_firmware', 'get_matrix_dims', 'has_matrix', 'get_device_name']
        device.load_methods()
        first = list(device.add_dbus_method.call_args_list)
        device.add_dbus_method.reset_mock()
        device.load_methods()
        self.assertEqual(device.add_dbus_method.call_args_list, first)
        names = [(call.args[0], call.args[1]) for call in first]
        self.assertEqual(len(names), len(set(names)))
