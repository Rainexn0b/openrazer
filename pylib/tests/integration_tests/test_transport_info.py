# SPDX-License-Identifier: GPL-2.0-or-later

"""Test-only metadata service on the activation-free bus; no device profiles."""

import multiprocessing
import os
import traceback
import unittest

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse


class TransportFixture(dbus.service.Object):
    def __init__(self, bus, loop):
        self.loop = loop
        self.name = dbus.service.BusName('org.razer', bus)
        super().__init__(bus, '/org/razer/device/NAGA123')

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceName(self):
        return 'Test fixture, not a model-name identity'

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceType(self):
        return 'mouse'

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDriverVersion(self):
        return 'test'

    @dbus.service.method('razer.device.misc', out_signature='ai')
    def getVidPid(self):
        return [0x1532, 0x00A4]

    @dbus.service.method('razer.device.misc', out_signature='b')
    def hasMatrix(self):
        return False

    @dbus.service.method('razer.device.misc', out_signature='a{sv}')
    def getTransportInfo(self):
        from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
        from openrazer_daemon.misc.transport import naga_transport_info_dbus
        physical = '0003:1532:00A4.0001'
        identity = DeviceIdentity(DeviceRoute(physical + '/slot1', physical, 'DOCK123', 1), 'NAGA123', 7)
        return naga_transport_info_dbus(identity, 0x1532, 0x00A4, 0x00E8)

    @dbus.service.method('test.fixture', in_signature='', out_signature='')
    def quit(self):
        self.loop.quit()


def run_fixture(ready):
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    try:
        DBusGMainLoop(set_as_default=True)
        loop = GLib.MainLoop()
        fixture = TransportFixture(dbus.SessionBus(), loop)
    except BaseException:
        ready.send(traceback.format_exc())
        ready.close()
        raise
    ready.send(None)
    ready.close()
    loop.run()
    fixture.remove_from_connection()


class TransportInfoBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; never use the desktop bus')
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        self._stopped = set()
        self.start_fixture()

    def start_fixture(self):
        context = multiprocessing.get_context('spawn')
        ready, child_ready = context.Pipe(duplex=False)
        process = context.Process(target=run_fixture, args=(child_ready,))
        try:
            process.start()
        except BaseException:
            process.close()
            raise
        finally:
            child_ready.close()
        self.process = process
        self.addCleanup(self.stop_fixture, process)
        try:
            self.assertTrue(ready.poll(10), 'Metadata fixture did not become ready')
            self.assertIsNone(ready.recv())
        finally:
            ready.close()

    def stop_fixture(self, process):
        if process in self._stopped:
            return
        failure = None
        if process.is_alive():
            try:
                proxy = dbus.SessionBus().get_object('org.razer', '/org/razer/device/NAGA123')
                dbus.Interface(proxy, 'test.fixture').quit()
            except dbus.DBusException as error:
                failure = error
            process.join(5)
        if process.is_alive():
            process.terminate()
            process.join(5)
        if process.is_alive():
            process.kill()
            process.join(5)
        status = process.exitcode
        process.close()
        self._stopped.add(process)
        self.assertIsNone(failure, 'Could not stop metadata fixture over its private bus')
        self.assertEqual(status, 0, 'Metadata fixture failed to stop cleanly')

    def test_real_introspection_and_variant_response_preserve_physical_identity(self):
        mouse = RazerMouse('NAGA123')
        self.assertTrue(mouse.has('transport_info'))
        self.assertFalse(mouse.has('supported_poll_rates'))
        result = mouse.transport_info
        self.assertEqual(result['transport'], 'mouse_dock_pro')
        self.assertEqual(result['physical_pid'], 0x00A4)
        self.assertEqual(result['device_pid'], 0x00E8)
        self.assertEqual(result['parent_serial'], 'DOCK123')
        self.assertEqual(result['generation'], 7)
        self.assertFalse(result['device_mode_control'])
        self.assertFalse(result['remapping_supported'])
        self.assertEqual((int(mouse._vid), int(mouse._pid)), (0x1532, 0x00A4))
        xml = dbus.Interface(mouse._dbus, 'org.freedesktop.DBus.Introspectable').Introspect()
        self.assertIn('type="a{sv}"', xml)

    def test_old_client_does_not_follow_new_owner_with_same_serial_and_generation(self):
        old = RazerMouse('NAGA123')
        before = old.transport_info
        owner = dbus.SessionBus().get_name_owner('org.razer')
        self.stop_fixture(self.process)
        self.start_fixture()
        self.assertNotEqual(owner, dbus.SessionBus().get_name_owner('org.razer'))
        with self.assertRaises(dbus.DBusException):
            _ = old.transport_info
        new = RazerMouse('NAGA123')
        self.assertEqual(new.transport_info, before)
