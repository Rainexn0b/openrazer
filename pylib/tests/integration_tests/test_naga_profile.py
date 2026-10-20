# SPDX-License-Identifier: GPL-2.0-or-later

"""The shared profile must not change either existing Naga transport's API."""

import xml.etree.ElementTree as ET

import dbus
from openrazer.client import DeviceManager

from pylib.tests.integration_tests._fake_daemon import FakeDaemonTestCase


class NagaProfileTest(FakeDaemonTestCase):
    DEVICES = (('razernagav3prowired', 'NAGAWIRED'), ('razernagav3prowireless', 'NAGARECEIVER'))

    def test_direct_transport_capabilities_and_polling_are_unchanged(self):
        devices = {device.serial: device for device in DeviceManager().devices}
        self.assertCountEqual(devices, ['NAGAWIRED', 'NAGARECEIVER'])
        for serial, pid in (('NAGAWIRED', 0x00E7), ('NAGARECEIVER', 0x00E8)):
            with self.subTest(serial=serial):
                device = devices[serial]
                self.assertEqual((device._vid, device._pid), (0x1532, pid))
                self.assertEqual(device.max_dpi, 50000)
                # The existing direct profiles validate these rates but do not
                # yet export the optional supported-poll-rates endpoint.
                self.assertFalse(device.has('supported_poll_rates'))
                with self.assertRaises(NotImplementedError):
                    _ = device.supported_poll_rates
                for rate in (125, 500, 1000):
                    device.poll_rate = rate
                    self.assertEqual(device.poll_rate, rate)
                    self.assertEqual(self._fakes[serial].get('poll_rate'), str(rate))
                with self.assertRaises(dbus.DBusException):
                    device.poll_rate = 8000
                self.assertEqual(device.poll_rate, 1000)
                self.assertEqual(self._fakes[serial].get('poll_rate'), '1000')
                self.assertEqual(device.scroll_mode_options, ['tactile', 'free_spin', 'precision_tactile'])
                proxy = dbus.SessionBus().get_object('org.razer', '/org/razer/device/' + serial)
                xml = dbus.Interface(proxy, 'org.freedesktop.DBus.Introspectable').Introspect()
                interfaces = {interface.attrib['name']: interface for interface in ET.fromstring(xml).findall('interface')}
                misc_methods = {method.attrib['name'] for method in interfaces['razer.device.misc'].findall('method')}
                self.assertIn('getDeviceMode', misc_methods)
                self.assertIn('setDeviceMode', misc_methods)
                self.assertNotIn('getTransportInfo', misc_methods)

    def tearDown(self):
        self.check_daemon_log()
