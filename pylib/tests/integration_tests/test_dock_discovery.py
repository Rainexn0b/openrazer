# SPDX-License-Identifier: GPL-2.0-or-later

"""Opted-in actual daemon, passive watcher and explicit handovers; fake files only."""

import os
import select
import threading
from types import SimpleNamespace
import unittest

import dbus
import dbus.service

from openrazer._fake_driver import FakeDevice
from openrazer.client.devices import RazerDevice
from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.misc.dock_notifications import DockNotifications
from openrazer_daemon.misc.dock_transport import DockTarget
from pylib.tests.integration_tests._fake_daemon import IsolatedDaemon
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


class PipeNotifications(DockNotifications):
    """Drive real watcher/ack logic with a test-owned notification pipe."""

    def __init__(self, descriptor, changed):
        super().__init__(descriptor, changed, poll_factory=lambda: self)
        self._read_pipe, self._write_pipe = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
        self._poll = select.poll()
        self._poll.register(self._read_pipe, select.POLLIN)

    def register(self, _descriptor, _events):
        pass

    def poll(self, timeout):
        if not self._poll.poll(timeout):
            return []
        os.read(self._read_pipe, 4096)
        return [(self._descriptor, select.POLLPRI)]

    def emit(self):
        os.write(self._write_pipe, b'1')

    def close(self):
        super().close()
        for name in ('_read_pipe', '_write_pipe'):
            descriptor = getattr(self, name)
            if descriptor is not None:
                os.close(descriptor)
                setattr(self, name, None)


class EventDaemon(IsolatedDaemon):
    def _init_device_lifecycle(self):
        super()._init_device_lifecycle()
        fixture = self.fixture
        fixture.state = self._lifecycle

        def factory(descriptor, changed):
            def notification():
                future = changed()
                self.fixture_verified(future)
            return PipeNotifications(descriptor, notification)
        self._candidate_dock_discovery._watcher_factory = factory


class DiscoveryFixture(dbus.service.Object):
    def __init__(self, bus, loop, root, ready):
        from gi.repository import GLib
        self.loop, self.root, self.ready = loop, root, ready
        self.idle_add = GLib.idle_add
        self.release = threading.Event()
        self.release.set()
        self.pending = None
        self.signal_events = []
        self.hold_identity = False
        self.identity_reads = 0
        self.waiters = []
        super().__init__(bus, '/test/dock')

    def bootstrap(self):
        self.fake = FakeDevice('razermousedockpro', serial='DOCK123\n', tmp_dir=str(self.root.parent))
        self.fake.set('mouse_connected', '1\n')
        self.fake.set('mouse_identity', DockTarget(1, 1, 'NAGA123').header().decode('ascii') + '\n')
        daemon = EventDaemon.__new__(EventDaemon)
        daemon.fixture = self
        daemon.fixture_verified = self.verified
        self.daemon = daemon
        daemon.__init__(test_dir=str(self.root.parent), _candidate_docks=True, _candidate_receivers=True)
        daemon._main_loop = self.loop
        self.state, self.collection = daemon._lifecycle, daemon._razer_devices
        self.manager = daemon._candidate_dock_discovery
        self.device = SimpleNamespace(sys_name=self.root.name, sys_path=str(self.root))
        epoch = self.state.observe(self.device)
        self.parent = self.manager.register(epoch, device_path=str(self.root), device_number=0,
                                            config=daemon._config, persistence=daemon._persistence, testing=True,
                                            additional_interfaces=[], additional_methods=[], unknown_serial_counter={}).result(5)
        self.manager.notify(epoch).result(5)
        for _ in range(10):
            with self.state.lock:
                workers = list(self.manager.children._workers | self.manager._verifications)
            if not workers:
                break
            for worker in workers:
                worker.join(5)
        self.epoch = epoch
        control = self.manager.children._parents[self.root.name].control
        read = control._io.read

        def instrumented(name):
            if self.state.lock._is_owned():
                raise RuntimeError('Device I/O under collection lock')
            if name == 'mouse_identity':
                self.identity_reads += 1
                if self.hold_identity:
                    self.hold_identity = False
                    self.ready.send('identity-held')
                    if not self.release.wait(5):
                        raise RuntimeError('Missing identity release')
            return read(name)
        control._io.read = instrumented
        added, removed = daemon.device_added, daemon.device_removed

        def add():
            self.signal_events.append('added')
            added()

        def remove():
            self.signal_events.append('removed')
            removed()
        daemon.device_added, daemon.device_removed = add, remove

    def verified(self, future):
        if future is None:
            return
        with self.state.lock:
            pending, self.pending = self.pending, None
        if pending is not None:
            def settle():
                last = future
                for _ in range(20):
                    with self.state.lock:
                        entry = self.manager._entries.get(self.epoch)
                        if entry is not None and entry.verifying is not None:
                            last = entry.verifying
                        workers = list(self.manager._verifications)
                    if not workers:
                        break
                    for worker in workers:
                        worker.join(5)
                self.completion(last, *pending)
            worker = threading.Thread(target=settle)
            self.waiters.append(worker)
            worker.start()

    def completion(self, future, reply, failure):
        def done(completed):
            try:
                completed.result()
                error = None
            except Exception as caught:
                error = str(caught)

            def emit():
                if error is None:
                    reply(True)
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            self.idle_add(emit)
        future.add_done_callback(done)

    @dbus.service.method('test.fixture', out_signature='b', async_callbacks=('reply', 'failure'))
    def setState(self, state, generation, reply, failure):
        self.fake.set('mouse_connected', {'up': '1\n', 'down': '0\n', 'unknown': '?\n'}[str(state)])
        self.fake.set('mouse_identity', DockTarget(1, int(generation), 'NAGA123').header().decode('ascii') + '\n')
        with self.state.lock:
            self.pending = reply, failure
        self.manager._entries[self.epoch].watcher.emit()

    @dbus.service.method('test.fixture', out_signature='b', async_callbacks=('reply', 'failure'))
    def removeParent(self, reply, failure):
        future = self.daemon._remove_device(self.device)
        self.ready.send('parent-fenced')
        self.completion(future, reply, failure)

    @dbus.service.method('test.fixture')
    def holdIdentity(self):
        self.release.clear()
        self.hold_identity = True

    @dbus.service.method('test.fixture')
    def releaseWorker(self):
        self.release.set()

    @dbus.service.method('test.fixture', out_signature='b')
    def ping(self):
        return True

    @dbus.service.method('test.fixture', out_signature='as')
    def events(self):
        return self.signal_events

    @dbus.service.method('test.fixture')
    def clearEvents(self):
        self.signal_events.clear()

    @dbus.service.method('test.fixture', out_signature='as')
    def serials(self):
        return self.collection.serials()

    @dbus.service.method('test.fixture', out_signature='u')
    def identityReads(self):
        return self.identity_reads

    @dbus.service.method('test.fixture', out_signature='b', async_callbacks=('reply', 'failure'))
    def settle(self, reply, failure):
        del failure
        self.idle_add(lambda: reply(True) or False)

    @dbus.service.method('test.fixture', out_signature='b', async_callbacks=('reply', 'failure'))
    def returnReceiver(self, reply, failure):
        if not hasattr(self, 'receiver'):
            self.receiver = FakeDevice('razernagav3prowireless', serial='NAGA123\n', tmp_dir=str(self.root.parent / 'receiver'))
            self.receiver.set('device_last_activity', '-1')
        device = SimpleNamespace(sys_name='0003:1532:00E8.0001', sys_path=self.receiver._tmp_dir)
        epoch = self.state.observe(device)
        daemon = self.daemon
        future = self.manager.children.return_to_receiver(
            self.collection['NAGA123'].identity, daemon._candidate_receiver_lifecycle, epoch,
            device_path=device.sys_path, device_number=1, config=daemon._config, persistence=daemon._persistence,
            testing=True, additional_interfaces=[], additional_methods=[], unknown_serial_counter={})
        self.completion(future, reply, failure)

    @dbus.service.method('test.fixture', out_signature='b', async_callbacks=('reply', 'failure'))
    def forward(self, reply, failure):
        owner = self.daemon._candidate_receiver_lifecycle.owner(self.collection['NAGA123'].identity)
        self.completion(self.manager.children.handover(self.parent, str(self.root), owner), reply, failure)

    @dbus.service.method('test.fixture')
    def physicalLoops(self):
        self.daemon.sync_effects(True)
        self.daemon.get_sync_effects()
        self.daemon.suspend_devices()
        self.daemon.resume_devices()
        self.daemon._write_persistence(str(self.root.parent / 'persistence'), list(self.collection))

    @dbus.service.method('test.fixture')
    def quit(self):
        self.release.set()
        self.daemon.quit(None)

    def close_fixture(self):
        self.release.set()
        if hasattr(self, 'daemon') and not self.daemon._stopping:
            self.daemon.quit(None)
        for worker in self.waiters:
            worker.join(5)
            if worker.is_alive():
                raise RuntimeError('Fixture verification waiter did not drain')
        if hasattr(self, 'receiver'):
            self.receiver.close()
        if hasattr(self, 'fake'):
            self.fake.close()
        return not self.state.workers and not self.state.claims and not self.state.quarantined


class DockDiscoveryBusTest(unittest.TestCase):
    FIXTURE = DiscoveryFixture
    setUp = lifecycle_harness.DockLifecycleBusTest.setUp
    stop_fixture = lifecycle_harness.DockLifecycleBusTest.stop_fixture
    controller: object
    ready: object

    def test_real_daemon_discovers_distinct_parent_and_metadata_child(self):
        self.assertTrue(self.controller.settle())
        self.assertEqual(sorted(self.controller.serials()), ['DOCK123', 'NAGA123'])
        parent, child = RazerDevice('DOCK123'), RazerMouse('NAGA123')
        self.assertEqual(int(parent._pid), 0x00A4)
        self.assertFalse(parent.has('transport_info'))
        self.assertEqual(child.transport_info['physical_pid'], 0x00A4)
        self.assertEqual(child.transport_info['device_pid'], 0x00E8)
        for capability in ('dpi', 'poll_rate', 'supported_poll_rates', 'lighting', 'battery'):
            self.assertFalse(child.has(capability))
        self.controller.physicalLoops()
        self.assertEqual(child.transport_info['parent_serial'], 'DOCK123')

    def test_passive_unknown_has_no_removal_and_same_up_value_detects_new_generation(self):
        self.controller.settle()
        child = RazerMouse('NAGA123')
        generation = child.transport_info['generation']
        self.controller.clearEvents()
        with self.assertRaises(dbus.DBusException):
            self.controller.setState('unknown', 1)
        self.assertEqual(list(self.controller.events()), [])
        self.assertIn('NAGA123', self.controller.serials())
        with self.assertRaises(dbus.DBusException):
            _ = child.transport_info
        self.assertTrue(self.controller.setState('up', 1))
        self.assertEqual(child.transport_info['generation'], generation)
        self.assertEqual(list(self.controller.events()), [])
        self.assertTrue(self.controller.setState('up', 2))
        self.controller.settle()
        self.assertEqual(list(self.controller.events()), ['removed', 'added'])
        self.assertGreater(RazerMouse('NAGA123').transport_info['generation'], generation)

    def test_parent_removal_is_responsive_during_blocked_identity_verification(self):
        self.controller.settle()
        self.controller.holdIdentity()
        errors = []

        def change():
            bus = dbus.SessionBus(private=True)
            try:
                controller = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                controller.setState('up', 2)
            except dbus.DBusException:
                errors.append('cancelled')
            finally:
                bus.close()
        worker = threading.Thread(target=change)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'identity-held')
            self.assertTrue(self.controller.ping(timeout=2))
            # Async removal must not monopolize GLib while its worker drains.
            results, removal_errors = [], []

            def remove():
                bus = dbus.SessionBus(private=True)
                try:
                    controller = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                    results.append(bool(controller.removeParent()))
                except BaseException as error:
                    removal_errors.append(error)
                finally:
                    bus.close()
            removal = threading.Thread(target=remove)
            removal.start()
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'parent-fenced')
            self.assertTrue(self.controller.ping(timeout=2))
        finally:
            self.controller.releaseWorker()
            worker.join(5)
            if 'removal' in locals():
                removal.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(removal.is_alive())
        self.assertEqual(errors, ['cancelled'])
        self.assertEqual(removal_errors, [])
        self.assertEqual(results, [True])
        self.assertEqual(list(self.controller.serials()), [])

    def test_explicit_round_trips_emit_transport_pairs_and_never_auto_evict_receiver(self):
        self.controller.settle()
        docked = RazerMouse('NAGA123')
        self.controller.clearEvents()
        self.assertTrue(self.controller.returnReceiver())
        self.controller.settle()
        self.assertEqual(list(self.controller.events()), ['removed', 'added'])
        receiver = RazerMouse('NAGA123')
        self.assertFalse(receiver.has('transport_info'))
        receiver.dpi = (1600, 3200)
        self.controller.clearEvents()
        with self.assertRaises(dbus.DBusException):
            self.controller.setState('up', 1)  # Notification is NOT a handover request.
        self.assertEqual(receiver.dpi, (1600, 3200))
        self.assertEqual(list(self.controller.events()), [])
        self.assertTrue(self.controller.forward())
        self.controller.settle()
        self.assertEqual(list(self.controller.events()), ['removed', 'added'])
        self.assertEqual(RazerMouse('NAGA123').transport_info['transport'], 'mouse_dock_pro')
        self.controller.clearEvents()
        self.assertTrue(self.controller.returnReceiver())
        self.controller.settle()
        self.assertEqual(list(self.controller.events()), ['removed', 'added'])
        self.assertEqual(RazerMouse('NAGA123').dpi, (1600, 3200))
        with self.assertRaises(dbus.DBusException):
            _ = docked.transport_info
        self.assertTrue(self.controller.removeParent())
        self.assertEqual(list(self.controller.serials()), ['NAGA123'])
