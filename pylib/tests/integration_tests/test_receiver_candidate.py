# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual inherited receiver endpoints and background workers, fake files only."""

import configparser
import json
import threading
from types import SimpleNamespace
import unittest

import dbus
import dbus.service

from openrazer._fake_driver import FakeDevice
from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.misc.receiver_candidate import CandidateReceiverRegistration
from pylib.tests.integration_tests import test_receiver_handover as handover_harness


class CandidateReceiverFixture(handover_harness.HandoverFixture):
    def bootstrap(self):
        self.fake = FakeDevice('razernagav3prowireless', serial='NAGA123\n', tmp_dir=str(self.root.parent))
        self.fake.set('device_last_activity', '-1')
        config = configparser.ConfigParser()
        config['Startup'] = {'restore_persistence': 'false', 'battery_notifier': 'false'}
        persistence = configparser.ConfigParser()
        persistence.status = {'changed': False}
        device = SimpleNamespace(sys_name=self.fake._tmp_dir.rsplit('/', 1)[1], sys_path=self.fake._tmp_dir)
        epoch = self.state.observe(device)
        with self.state.gate(device.sys_name):
            self.registration = CandidateReceiverRegistration(
                self.state, self.collection, epoch, device_path=device.sys_path, device_number=1,
                config=config, persistence=persistence, testing=True, additional_interfaces=[],
                additional_methods=[], unknown_serial_counter={})
        self.receiver_service, self.receiver = self.registration.service, self.registration.owner
        self.source_worker = None
        self.hold_dpi = False
        original_path = self.receiver_service.get_driver_path

        def path(name):
            if name == 'dpi' and self.hold_dpi:
                self.hold_dpi = False
                self.ready.send('dpi-held')
                if not self.release.wait(5):
                    raise RuntimeError('Missing candidate DPI release')
            return original_path(name)
        self.receiver_service.get_driver_path = path
        original_retire = self.receiver_service.receiver_operations.retire
        self.original_retire = original_retire

        def retire():
            original_retire()
            self.ready.send('source-retired')
        self.receiver_service.receiver_operations.retire = retire

    @dbus.service.method('test.fixture')
    def holdNextDPI(self):
        self.release.clear()
        self.hold_dpi = True

    @dbus.service.method('test.fixture', out_signature='s')
    def sourceState(self):
        service = self.receiver_service
        return json.dumps({'stage': service._receiver_stage, 'active': service.receiver_operations._active,
                           'monitor_alive': service._mouse_monitor.is_alive(),
                           'battery_alive': service._battery_manager._battery_thread.is_alive(),
                           'pin_open': service._receiver_directory is not None,
                           'mode': self.fake.get('device_mode', binary=True).hex()})

    @dbus.service.method('test.fixture')
    def quit(self):
        self.release.set()
        self.loop.quit()

    def close_fixture(self):
        # Runs after GLib exits, never on the D-Bus dispatch stack. Retire first
        # so queued response callbacks cannot prevent worker/drain completion.
        self.release.set()
        registration = getattr(self, 'registration', None)
        complete = True
        if registration is not None:
            registration.retire()
            with self.state.gate(registration.epoch.device_id):
                complete = registration.drain()
            registration.service.receiver_operations.retire = self.original_retire
        complete = self.manager.close() and complete
        if hasattr(self, 'fake'):
            self.fake.close()
        return complete


class ReceiverCandidateBusTest(unittest.TestCase):
    FIXTURE = CandidateReceiverFixture
    setUp = handover_harness.ReceiverHandoverBusTest.setUp
    stop_fixture = handover_harness.ReceiverHandoverBusTest.stop_fixture
    controller: object
    ready: object

    def test_real_candidate_keeps_direct_api_and_becomes_a_docked_child(self):
        mouse = RazerMouse('NAGA123')
        self.assertEqual((int(mouse._vid), int(mouse._pid)), (0x1532, 0x00E8))
        self.assertEqual(mouse.max_dpi, 50000)
        self.assertEqual(mouse.dpi, (800, 800))
        self.assertEqual(mouse.poll_rate, 500)
        self.assertFalse(mouse.has('supported_poll_rates'))
        self.assertFalse(mouse.has('transport_info'))
        mouse.dpi = (1600, 3200)
        self.assertEqual(mouse.dpi, (1600, 3200))
        for rate in (125, 500, 1000):
            mouse.poll_rate = rate
            self.assertEqual(mouse.poll_rate, rate)
        misc = dbus.Interface(mouse._dbus, 'razer.device.misc')
        self.assertEqual(misc.getDeviceMode(), '3:0')
        self.assertEqual(self.controller.handover(), 'NAGA123')
        source = json.loads(self.controller.sourceState())
        self.assertEqual(source, {'stage': 'retired', 'active': 0, 'monitor_alive': False,
                                  'battery_alive': False, 'pin_open': False, 'mode': '0300'})
        docked = RazerMouse('NAGA123')
        self.assertEqual(docked.transport_info['physical_pid'], 0x00A4)
        self.assertEqual(docked.transport_info['device_pid'], 0x00E8)
        self.assertFalse(docked.has('poll_rate'))
        with self.assertRaises(dbus.DBusException):
            _ = mouse.dpi

    def test_real_slow_rpc_runs_off_glib_and_is_cancelled_before_transfer(self):
        mouse = RazerMouse('NAGA123')
        self.controller.holdNextDPI()
        reading_result, reading_errors, transfer_result, transfer_errors = [], [], [], []

        def read():
            bus = dbus.SessionBus(private=True)
            try:
                proxy = bus.get_object('org.razer', '/org/razer/device/NAGA123')
                reading_result.append(dbus.Interface(proxy, 'razer.device.dpi').getDPI())
            except dbus.DBusException as error:
                reading_errors.append(error.get_dbus_name())
            finally:
                bus.close()

        def transfer():
            bus = dbus.SessionBus(private=True)
            try:
                control = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                transfer_result.append(str(control.handover()))
            except BaseException as error:
                transfer_errors.append(error)
            finally:
                bus.close()
        reader, mover = threading.Thread(target=read), threading.Thread(target=transfer)
        reader.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'dpi-held')
            self.assertTrue(self.controller.ping(timeout=2))
            mover.start()
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'source-retired')
            self.assertTrue(self.controller.ping(timeout=2))
            self.assertTrue(mover.is_alive())
            self.assertNotIn('NAGA123', self.controller.serials())
        finally:
            self.controller.releaseWorker()
            reader.join(5)
            if mover.ident is not None:
                mover.join(5)
        self.assertFalse(reader.is_alive())
        self.assertFalse(mover.is_alive())
        self.assertEqual(reading_result, [])
        self.assertEqual(reading_errors, ['org.razer.Error.NotReady'])
        self.assertEqual(transfer_errors, [])
        self.assertEqual(transfer_result, ['NAGA123'])
        self.assertEqual(json.loads(self.controller.sourceState())['active'], 0)
        with self.assertRaises(NotImplementedError):
            _ = mouse.transport_info  # Old client cannot infer new capabilities.
