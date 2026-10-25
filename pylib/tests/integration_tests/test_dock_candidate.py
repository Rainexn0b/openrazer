# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual pinned physical dock endpoints on an activation-free private bus."""

import configparser
import threading
from types import SimpleNamespace
import unittest

import dbus
import dbus.service

from openrazer._fake_driver import FakeDevice
from openrazer.client.devices import RazerDevice
from openrazer_daemon.misc.dock_candidate import CandidateDockRegistration
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


class DockCandidateFixture(lifecycle_harness.LifecycleFixture):
    def bootstrap(self):
        self.fake = FakeDevice('razermousedockpro', serial='DOCK123\n', tmp_dir=str(self.root.parent))
        config = configparser.ConfigParser()
        config['Startup'] = {'restore_persistence': 'true', 'persistence_dual_boot_quirk': 'true'}
        persistence = configparser.ConfigParser()
        persistence.status = {'changed': False}
        del self.collection[self.parent.route.device_id]  # Replace only the harness's unpublished mock.
        epoch = self.state.observe(SimpleNamespace(sys_name=self.root.name, sys_path=str(self.root)))
        self.registration = CandidateDockRegistration(self.state, self.collection, epoch)
        with self.state.gate(epoch.device_id):
            self.registration.execute(device_path=str(self.root), device_number=0, config=config, persistence=persistence,
                                      testing=True, additional_interfaces=[], additional_methods=[], unknown_serial_counter={})
        self.hold_brightness = False
        service = self.registration.service
        original = service.get_driver_path

        def path(name):
            if name == 'matrix_brightness' and self.hold_brightness:
                self.hold_brightness = False
                self.ready.send('physical-rpc-held')
                if not self.release.wait(5):
                    raise RuntimeError('Missing physical RPC release')
            return original(name)
        service.get_driver_path = path

    def close_fixture(self):
        self.release.set()
        registration = getattr(self, 'registration', None)
        complete = registration is None or registration.close()
        complete = self.manager.close() and complete
        if hasattr(self, 'fake'):
            self.fake.close()
        return complete

    @dbus.service.method('test.fixture')
    def holdBrightness(self):
        self.release.clear()
        self.hold_brightness = True

    @dbus.service.method('test.fixture')
    def retirePhysical(self):
        self.registration.retire()

    @dbus.service.method('test.fixture', out_signature='ay')
    def endpoint(self):
        return self.fake.get('matrix_effect_static', binary=True)


class DockCandidateBusTest(unittest.TestCase):
    FIXTURE = DockCandidateFixture
    setUp = lifecycle_harness.DockLifecycleBusTest.setUp
    stop_fixture = lifecycle_harness.DockLifecycleBusTest.stop_fixture
    controller: object
    ready: object

    def test_actual_client_sees_only_physical_dock_apis_and_lighting(self):
        dock = RazerDevice('DOCK123')
        self.assertEqual(int(dock._pid), 0x00A4)
        self.assertEqual(dock.name, 'Razer Mouse Dock Pro')
        self.assertTrue(dock.has('brightness'))
        self.assertTrue(dock.has('lighting_static'))
        for capability in ('dpi', 'poll_rate', 'supported_poll_rates', 'battery', 'transport_info'):
            self.assertFalse(dock.has(capability))
        dock.brightness = 50
        self.assertEqual(dock.brightness, 50.0)
        chroma = dbus.Interface(dock._dbus, 'razer.device.lighting.chroma')
        chroma.setStatic(1, 2, 3)
        self.assertEqual(bytes(self.controller.endpoint()), b'\x01\x02\x03')
        self.assertEqual(list(self.controller.serials()), ['DOCK123'])

    def test_physical_rpc_does_not_block_glib_and_retirement_fences_late_io(self):
        self.controller.holdBrightness()
        errors = []

        def write():
            bus = dbus.SessionBus(private=True)
            try:
                brightness = dbus.Interface(bus.get_object('org.razer', '/org/razer/device/DOCK123'), 'razer.device.lighting.brightness')
                brightness.setBrightness(25)
            except dbus.DBusException as error:
                errors.append(error.get_dbus_name())
            finally:
                bus.close()
        worker = threading.Thread(target=write)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'physical-rpc-held')
            self.assertTrue(self.controller.ping(timeout=2))
            self.controller.retirePhysical(timeout=2)
            self.assertEqual(list(self.controller.serials()), [])
            self.assertTrue(worker.is_alive())
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ['org.razer.Error.NotReady'])
