# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual candidate transactions under async ownership; temporary sysfs only."""

# Inherited D-Bus methods are installed dynamically.
# pylint: disable=no-member

from concurrent.futures import CancelledError
import errno
import os
import queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from daemon.tests import test_receiver_candidate as candidate_harness
from daemon.tests.test_dock_transport import PARENT, TARGET, ScriptIO
from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless
from openrazer_daemon.misc.receiver_candidate import CandidateNagaReceiver, CandidateReceiverRegistration
from openrazer_daemon.misc.receiver_lifecycle import ReceiverLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockControl
from openrazer_daemon.misc.device_identity import DeviceIdentity


class ReceiverLifecycleTest(unittest.TestCase):
    def setUp(self):
        candidate_harness.ReceiverCandidateTest.setUp(self)
        publication = patch.object(DBusService, '_publish_dbus')
        publication.start()
        self.addCleanup(publication.stop)

    def lifecycle(self):
        manager = ReceiverLifecycle(self.state, self.collection, logger=Mock())
        self.addCleanup(lambda: self.assertTrue(manager.close()))
        self.manager = manager
        return manager

    def cleanup(self):
        candidate_harness.ReceiverCandidateTest.cleanup(self)

    def register(self, manager=None, epoch=None, **kwargs):
        with patch.object(DBusService, '_publish_dbus'):
            return (manager or self.manager).register(epoch or self.epoch, **{**self.kwargs, **kwargs})

    @staticmethod
    def block(entered, release):
        entered.set()
        if not release.wait(4):
            raise RuntimeError('Missing lifecycle barrier release')

    def result(self, future, code=None):
        if code is None:
            return future.result(4)
        with self.assertRaises(OSError) as raised:
            future.result(4)
        self.assertEqual(raised.exception.errno, code)
        return None

    def test_actual_registration_coalesces_and_uses_shared_maps(self):
        manager = self.lifecycle()
        entered, release = threading.Event(), threading.Event()
        execute = CandidateReceiverRegistration.execute

        def held(registration, **kwargs):
            self.assertFalse(self.state.lock._is_owned())
            self.block(entered, release)
            return execute(registration, **kwargs)
        with patch.object(CandidateReceiverRegistration, 'execute', held), patch.object(DBusService, '_publish_dbus'):
            first = manager.register(self.epoch, **self.kwargs)
            try:
                self.assertTrue(entered.wait(2))
                second = manager.register(self.epoch, **self.kwargs)
                self.assertIs(first, second)
                self.assertIn(self.epoch, self.state.discovery_workers)
                self.assertTrue(self.state.lock.acquire(timeout=1))
                self.state.lock.release()
            finally:
                release.set()
            identity = self.result(first)
        owner = manager.owner(identity)
        self.assertIs(owner.service, self.collection[identity.serial].dbus)
        self.assertIs(self.state.claims[identity.serial], self.epoch)
        self.assertIs(self.result(self.register()), identity)
        self.assertEqual(owner.service.getDeviceMode(), '3:0')

    def test_detach_during_mode_io_is_immediate_and_rollback_is_query_free(self):
        manager = self.lifecycle()
        entered, release = threading.Event(), threading.Event()
        original = CandidateNagaReceiver.get_driver_path

        def held(service, name):
            if name == 'device_mode':
                self.block(entered, release)
            return original(service, name)
        with patch.object(CandidateNagaReceiver, 'get_driver_path', held), patch.object(DBusService, '_publish_dbus'), \
                patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            future = manager.register(self.epoch, **self.kwargs)
            try:
                self.assertTrue(entered.wait(2))
                detached = manager.detach(self.epoch)
                self.assertTrue(self.epoch.cancelled.is_set())
                self.assertNotIn('NAGA123', self.collection)
                self.assertFalse(detached.done())
                self.assertTrue(self.state.lock.acquire(timeout=1))
                self.state.lock.release()
            finally:
                release.set()
            self.result(future, errno.ESTALE)
            self.result(detached)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(manager._entries, {})

    def test_cancelled_queued_registration_never_constructs(self):
        manager = self.lifecycle()
        gate = self.state.gate(self.epoch.device_id)
        with gate, patch.object(CandidateReceiverRegistration, 'execute', side_effect=AssertionError('Cancelled construction')):
            future = manager.register(self.epoch, **self.kwargs)
            self.assertTrue(future.cancel())
        with self.assertRaises(CancelledError):
            future.result(3)
        self.assertTrue(manager.close())
        self.assertEqual(self.state.claims, {})
        self.assertEqual(manager._entries, {})

    def test_failed_serial_does_not_retry_or_fall_back(self):
        manager = self.lifecycle()
        self.fake.set('device_serial', '')
        self.result(self.register(), errno.EAGAIN)
        self.assertEqual(manager._entries, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_worker_construction_and_start_failures_leave_epoch_retryable(self):
        manager = self.lifecycle()
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.receiver_lifecycle.threading.' + name, side_effect=RuntimeError('No lifecycle worker')):
                with self.assertRaisesRegex(RuntimeError, 'No lifecycle worker'):
                    self.register().result(3)
            self.assertEqual(manager._entries, {})
            self.assertEqual(manager._workers, set())
            self.assertEqual(self.state.discovery_workers, {})
            self.assertTrue(self.state.current(self.epoch))
        self.assertIsNotNone(self.result(self.register()))

    def test_completed_future_callbacks_remain_owned_and_bound_admission(self):
        manager = self.lifecycle()
        entered, release = threading.Event(), threading.Event()
        errors = []
        construct_entered, construct_release = threading.Event(), threading.Event()
        execute = CandidateReceiverRegistration.execute

        def execute_held(registration, **kwargs):
            self.block(construct_entered, construct_release)
            return execute(registration, **kwargs)

        def callback(_future):
            try:
                self.assertFalse(self.state.lock._is_owned())
                with self.assertRaises(RuntimeError):
                    manager.close()
                self.block(entered, release)
            except BaseException as error:
                errors.append(error)
        with patch.object(CandidateReceiverRegistration, 'execute', execute_held), patch.object(DBusService, '_publish_dbus'), \
                patch('openrazer_daemon.misc.receiver_lifecycle.MAX_RECEIVER_REGISTRATIONS', 1):
            future = manager.register(self.epoch, **self.kwargs)
            future.add_done_callback(callback)
            try:
                self.assertTrue(construct_entered.wait(2))
                construct_release.set()
                self.assertTrue(entered.wait(2))
                other = self.state.observe(SimpleNamespace(sys_name='0003:1532:00E8.0002', sys_path='/fake/0003:1532:00E8.0002'))
                self.result(manager.register(other, **{**self.kwargs, 'device_path': other.sys_path}), errno.EBUSY)
                self.assertEqual(len(manager._workers), 1)
            finally:
                construct_release.set()
                release.set()
        self.assertEqual(errors, [])

    def test_detach_worker_start_failure_keeps_claim_until_explicit_cleanup(self):
        manager = self.lifecycle()
        identity = self.result(self.register())
        with patch('openrazer_daemon.misc.receiver_lifecycle.threading.Thread.start', side_effect=RuntimeError('No cleanup worker')):
            with self.assertRaisesRegex(RuntimeError, 'No cleanup worker'):
                manager.detach(self.epoch).result(3)
        self.assertNotIn(identity.serial, self.collection)
        self.assertIs(self.state.claims[identity.serial], self.epoch)
        self.assertTrue(manager.owns(self.epoch))
        self.result(manager.detach(self.epoch))
        self.assertEqual(self.state.claims, {})

    def test_newer_route_record_and_epoch_survive_stale_detach(self):
        manager = self.lifecycle()
        identity = self.result(self.register())
        with self.state.lock:
            self.state.retire(identity.route.device_id)
            del self.collection[identity.route.device_id]
            new_epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            self.collection.add(self.path.name, 'OTHER', Mock())
            replacement = self.collection['OTHER'].identity
        self.result(manager.detach(self.epoch))
        self.assertTrue(self.state.current(new_epoch))
        self.assertTrue(self.collection.is_current(replacement))
        self.result(manager.register(new_epoch, **self.kwargs), errno.EBUSY)

    def test_construct_quarantine_is_retained_without_automatic_cleanup_retry(self):
        manager = self.lifecycle()
        original = CandidateNagaReceiver._close_receiver_directory
        fail, descriptors = [True], []

        def close(service):
            if fail[0]:
                descriptors.append(service._receiver_directory)
                raise OSError(errno.EBUSY, 'Pinned resource held')
            original(service)
        self.fake.set('device_serial', '')
        with patch.object(CandidateNagaReceiver, '_close_receiver_directory', close):
            self.result(self.register(), errno.EAGAIN)
            self.assertTrue(manager.owns(self.epoch))
            self.assertIn(self.epoch, self.state.quarantined)
            self.assertEqual(len(descriptors), 1)
            os.fstat(descriptors[0])
            fail[0] = False
            self.result(manager.detach(self.epoch))
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(self.state.quarantined, {})
        self.assertEqual(manager._entries, {})

    def test_unpublish_quarantine_retries_only_failed_release_on_explicit_detach(self):
        manager = self.lifecycle()
        failing, calls = [False], []

        def unpublish(_service):
            calls.append('unpublish')
            if failing[0]:
                raise OSError(errno.EIO, 'Cannot detach D-Bus object')
        with patch.object(DBusService, '_unpublish_dbus', unpublish):
            self.result(self.register())
            failing[0] = True
            self.result(manager.detach(self.epoch), errno.EBUSY)
            self.assertTrue(manager.owns(self.epoch))
            self.assertIn('NAGA123', self.state.claims)
            self.assertIn(self.epoch, self.state.quarantined)
            failing[0] = False
            self.result(manager.detach(self.epoch))
        self.assertEqual(self.state.quarantined, {})
        self.assertEqual(self.state.claims, {})
        self.assertGreaterEqual(len(calls), 2)

    def test_shutdown_retires_real_workers_and_pending_rpc_without_dispatcher(self):
        manager = self.lifecycle()
        identity = self.result(self.register())
        service = manager.owner(identity).service
        callbacks = queue.Queue()
        service._receiver_idle_add = callbacks.put
        reply, failure = Mock(), Mock()
        service.getSerial(reply=reply, failure=failure)
        late = callbacks.get(timeout=2)
        manager.begin_close()
        self.assertTrue(manager.close())
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.claims, {})
        late()
        reply.assert_not_called()
        self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.NotReady')

    def test_existing_legacy_route_is_never_retrofitted_or_evicted(self):
        manager = self.lifecycle()
        legacy = Mock()
        self.collection.add(self.epoch.device_id, 'NAGA123', legacy)
        identity = self.collection['NAGA123'].identity
        self.result(self.register(), errno.EBUSY)
        self.assertTrue(self.collection.is_current(identity))
        legacy.close.assert_not_called()
        self.assertFalse(manager.owns(self.epoch))

    def test_owner_lookup_requires_the_exact_committed_identity(self):
        manager = self.lifecycle()
        identity = self.result(self.register())
        clone = DeviceIdentity(identity.route, identity.serial, identity.generation)
        with self.assertRaises(OSError) as raised:
            manager.owner(clone)
        self.assertEqual(raised.exception.errno, errno.ESTALE)
        self.assertIs(manager.owner(identity).identity, identity)

    def test_surrendered_source_removal_preserves_live_dock_child_and_claim(self):
        manager = self.lifecycle()
        identity = self.result(self.register())
        source = manager.owner(identity)
        self.collection.add(PARENT, 'DOCK123', Mock())
        parent = self.collection[PARENT].identity
        self.lock = self.state.lock
        io = ScriptIO(self)
        dock = DockLifecycle(self.state, self.collection, lambda *_args: Mock(),
                             control_factory=lambda *args: DockControl(*args, io=io))
        self.addCleanup(lambda: self.assertTrue(dock.close()))
        for _ in range(4):
            io.up()
            io.step('read', 'mouse_identity', TARGET.header() + b'\n')
            io.up()
        child = self.result(dock.handover(parent, '/fake/' + PARENT, source))
        claim = self.state.claims['NAGA123']
        self.result(manager.detach(self.epoch))
        self.assertTrue(self.collection.is_current(child))
        self.assertIs(self.state.claims['NAGA123'], claim)
        self.assertEqual(source.epoch.serial, '')
        self.assertFalse(manager.owns(self.epoch))
        self.assertEqual(list(io.script), [])


class CandidateDaemonLifecycleTest(unittest.TestCase):
    cleanup = ReceiverLifecycleTest.cleanup
    result = ReceiverLifecycleTest.result
    block = staticmethod(ReceiverLifecycleTest.block)

    def setUp(self):
        candidate_harness.ReceiverCandidateTest.setUp(self)
        self.daemon = object.__new__(RazerDaemon)
        self.daemon.logger = Mock()
        self.daemon._razer_devices = self.collection
        self.daemon._config, self.daemon._persistence = self.config, self.persistence
        self.daemon._test_dir = str(self.path.parent)
        self.daemon._device_classes = [RazerNagaV3ProWireless]
        self.daemon._unknown_serial_counter = {}
        self.daemon._candidate_receivers_requested = True
        self.daemon._init_device_lifecycle()
        self.state = self.daemon._lifecycle
        self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        self.device = SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path))
        self.manager = self.daemon._candidate_receiver_lifecycle
        self.daemon.device_added, self.daemon.device_removed = Mock(), Mock()
        self.callbacks = queue.Queue()
        patcher = patch('openrazer_daemon.daemon.GLib.idle_add', self.callbacks.put)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: self.assertTrue(self.manager.close()))

    def test_opted_dispatch_uses_candidate_and_coalesces_added_signal(self):
        with patch.object(DBusService, '_publish_dbus'), patch.object(self.daemon, '_construct_device', side_effect=AssertionError('Legacy factory')):
            first = self.daemon._dispatch_device(self.device, [])
            second = self.daemon._dispatch_device(self.device, [])
            identity = self.result(first)
            self.assertIs(self.result(second), identity)
        self.callbacks.get(timeout=2)()
        self.callbacks.get(timeout=2)()
        self.daemon.device_added.assert_called_once_with()
        self.assertIsInstance(self.collection[identity.serial].dbus, CandidateNagaReceiver)

    def test_opted_startup_returns_without_waiting_for_candidate_io(self):
        entered, release = threading.Event(), threading.Event()
        execute = CandidateReceiverRegistration.execute

        def held(registration, **kwargs):
            self.block(entered, release)
            return execute(registration, **kwargs)
        with patch.object(CandidateReceiverRegistration, 'execute', held), patch.object(DBusService, '_publish_dbus'):
            self.daemon._load_devices(first_run=True)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.collection.serials(), [])
            finally:
                release.set()
            identity = self.result(self.manager.register(self.epoch, **self.kwargs))
        self.assertIsNotNone(identity)
        self.daemon.device_added.assert_not_called()
        self.assertTrue(self.callbacks.empty())

    def test_opted_remove_never_runs_legacy_close_or_persistence_sampling(self):
        with patch.object(DBusService, '_publish_dbus'):
            identity = self.result(self.daemon._add_device(self.device))
        self.callbacks.get(timeout=2)()
        with patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')), \
                patch.object(self.daemon, '_write_persistence', side_effect=AssertionError('Removal sampling')):
            self.result(self.daemon._remove_device(self.device))
        self.callbacks.get(timeout=2)()
        self.assertNotIn(identity.serial, self.collection)
        self.daemon.device_removed.assert_called_once_with()

    def test_stale_added_callback_after_remove_emits_no_late_added_signal(self):
        with patch.object(DBusService, '_publish_dbus'):
            self.result(self.daemon._add_device(self.device))
        stale_added = self.callbacks.get(timeout=2)
        self.result(self.daemon._remove_device(self.device))
        stale_added()
        self.callbacks.get(timeout=2)()
        self.daemon.device_added.assert_not_called()
        self.daemon.device_removed.assert_called_once_with()

    def test_opted_quit_signals_background_workers_before_shared_worker_joins(self):
        with patch.object(DBusService, '_publish_dbus'):
            self.result(self.daemon._add_device(self.device, _startup=True))
        self.daemon._main_loop, self.daemon._udev_observer = Mock(), Mock()
        self.daemon._persistence_file = None
        self.daemon.write_persistence = Mock()
        with patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            self.daemon.quit(None)
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])
        self.daemon._main_loop.quit.assert_called_once_with()

    def test_default_daemon_does_not_construct_candidate_manager(self):
        self.daemon._candidate_receivers_requested = False
        with patch('openrazer_daemon.misc.receiver_lifecycle.ReceiverLifecycle', side_effect=AssertionError('Default activation')):
            self.daemon._init_device_lifecycle()
        self.assertIsNone(self.daemon._candidate_receiver_lifecycle)

    def test_opted_busy_receiver_never_schedules_legacy_retries_or_falls_back(self):
        self.fake.set('device_serial', '')
        with patch.object(self.daemon, '_construct_device', side_effect=AssertionError('Legacy fallback')), \
                patch.object(self.daemon, '_schedule_device_retry', side_effect=AssertionError('Legacy retry')):
            self.result(self.daemon._dispatch_device(self.device, []), errno.EAGAIN)
        self.daemon.device_added.assert_not_called()
        self.assertEqual(self.state.pending_retries, {})
        self.assertEqual(self.state.claims, {})

    def test_opted_remove_while_shutdown_is_fenced_does_not_queue_new_cleanup(self):
        with patch.object(DBusService, '_publish_dbus'):
            identity = self.result(self.daemon._add_device(self.device, _startup=True))
        self.daemon._stopping = True
        self.assertIsNone(self.daemon._remove_device(self.device))
        self.assertTrue(self.collection.is_current(identity))
        self.manager.begin_close()
        self.assertTrue(self.manager.close())

    def test_disappearing_receiver_match_is_a_future_error_not_a_collector_exception(self):
        request_thread = threading.current_thread()
        matching_threads = []

        def disappeared(_name, _path):
            matching_threads.append(threading.current_thread())
            raise FileNotFoundError(errno.ENOENT, 'Receiver disappeared during matching')
        with patch.object(RazerNagaV3ProWireless, 'match', disappeared):
            future = self.daemon._dispatch_device(self.device, [])
            self.result(future, errno.ENOENT)
        self.assertEqual(len(matching_threads), 1)
        self.assertIsNot(matching_threads[0], request_thread)
        self.assertEqual(self.state.claims, {})
