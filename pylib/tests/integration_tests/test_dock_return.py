# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual dock child and compat receiver across repeated private-bus handovers."""

import configparser
import threading
from types import SimpleNamespace
import unittest

import dbus
import dbus.service

from openrazer._fake_driver import FakeDevice
from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.dbus_services.dock import DockNagaService
from openrazer_daemon.misc.receiver_lifecycle import ReceiverLifecycle
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


class ReturnFixture(lifecycle_harness.LifecycleFixture):
    def bootstrap(self):
        self.fake = FakeDevice('razernagav3prowireless', serial='NAGA123\n', tmp_dir=str(self.root.parent))
        self.fake.set('device_last_activity', '-1')
        self.receivers = ReceiverLifecycle(self.state, self.collection)
        self.device = SimpleNamespace(sys_name=self.fake._tmp_dir.rsplit('/', 1)[1], sys_path=self.fake._tmp_dir)
        config = configparser.ConfigParser()
        config['Startup'] = {'restore_persistence': 'false', 'battery_notifier': 'false'}
        persistence = configparser.ConfigParser()
        persistence.status = {'changed': False}
        self.kwargs = dict(device_path=self.device.sys_path, device_number=1, config=config,
                           persistence=persistence, testing=True, additional_interfaces=[], additional_methods=[], unknown_serial_counter={})
        self.hold_cleanup = False
        fixture = self

        class HeldSource(DockNagaService):
            def _unpublish_dbus(self):
                if fixture.hold_cleanup:
                    fixture.hold_cleanup = False
                    fixture.ready.send('source-draining')
                    if not fixture.release.wait(5):
                        raise RuntimeError('Missing source cleanup release')
                super()._unpublish_dbus()
        self.manager._child_factory = lambda session, current: HeldSource(session, current, 'test')
        self.identity = self.manager.refresh(self.parent, self.root).result(5)

    def close_fixture(self):
        self.release.set()
        self.hold_cleanup = False
        receivers = getattr(self, 'receivers', None)
        complete = receivers is None or receivers.close()
        complete = self.manager.close() and complete
        if hasattr(self, 'fake'):
            self.fake.close()
        return complete

    def completion(self, future, reply, failure):
        def done(completed):
            try:
                result, error = completed.result(), None
            except Exception as caught:
                result, error = None, str(caught)

            def emit():
                if error is None:
                    self.identity = result
                    reply(result.serial)
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            self.idle_add(emit)
        future.add_done_callback(done)

    @dbus.service.method('test.fixture', out_signature='s', async_callbacks=('reply', 'failure'))
    def returnReceiver(self, reply, failure):
        epoch = self.state.observe(self.device)
        self.completion(self.manager.return_to_receiver(self.identity, self.receivers, epoch, **self.kwargs), reply, failure)

    @dbus.service.method('test.fixture', out_signature='s', async_callbacks=('reply', 'failure'))
    def forward(self, reply, failure):
        source = self.receivers.owner(self.identity)
        self.completion(self.manager.handover(self.parent, self.root, source), reply, failure)

    @dbus.service.method('test.fixture')
    def holdCleanup(self):
        self.release.clear()
        self.hold_cleanup = True

    @dbus.service.method('test.fixture', out_signature='s')
    def claimRoute(self):
        with self.state.lock:
            return self.state.claims['NAGA123'].device_id


class DockReturnBusTest(unittest.TestCase):
    FIXTURE = ReturnFixture
    setUp = lifecycle_harness.DockLifecycleBusTest.setUp
    stop_fixture = lifecycle_harness.DockLifecycleBusTest.stop_fixture
    controller: object
    ready: object

    def test_real_child_receiver_and_second_return_preserve_physical_identity_and_path_ownership(self):
        docked = RazerMouse('NAGA123')
        initial = docked.transport_info
        self.assertEqual(initial['physical_pid'], 0x00A4)
        self.assertEqual(self.controller.returnReceiver(), 'NAGA123')
        receiver = RazerMouse('NAGA123')
        self.assertEqual(int(receiver._pid), 0x00E8)
        self.assertFalse(receiver.has('transport_info'))
        self.assertFalse(receiver.has('supported_poll_rates'))
        self.assertEqual(receiver.dpi, (800, 800))
        receiver.dpi = (1600, 3200)
        self.assertEqual(receiver.dpi, (1600, 3200))
        misc = dbus.Interface(receiver._dbus, 'razer.device.misc')
        self.assertEqual(misc.getDeviceMode(), '3:0')
        with self.assertRaises(dbus.DBusException):
            _ = docked.transport_info  # Cached dock capabilities do not migrate.
        self.assertEqual(self.controller.forward(), 'NAGA123')
        second_dock = RazerMouse('NAGA123')
        self.assertGreater(second_dock.transport_info['generation'], initial['generation'])
        self.assertEqual(self.controller.returnReceiver(), 'NAGA123')
        second_receiver = RazerMouse('NAGA123')
        self.assertEqual(second_receiver.dpi, (1600, 3200))
        self.assertEqual(list(self.controller.serials()), ['DOCK123', 'NAGA123'])

    def test_glib_stays_responsive_while_source_unpublication_holds_the_claim(self):
        self.controller.holdCleanup()
        results, errors = [], []

        def transfer():
            bus = dbus.SessionBus(private=True)
            try:
                proxy = bus.get_object('org.razer', '/test/dock')
                results.append(str(dbus.Interface(proxy, 'test.fixture').returnReceiver()))
            except BaseException as error:
                errors.append(error)
            finally:
                bus.close()
        worker = threading.Thread(target=transfer)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'source-draining')
            self.assertTrue(self.controller.ping(timeout=2))
            self.assertEqual(list(self.controller.serials()), ['DOCK123'])
            self.assertTrue(str(self.controller.claimRoute()).endswith('/slot1'))
            self.assertTrue(worker.is_alive())
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, ['NAGA123'])
        self.assertIn('00E8.', str(self.controller.claimRoute()))
        self.assertEqual(RazerMouse('NAGA123').dpi, (800, 800))
