# SPDX-License-Identifier: GPL-2.0-or-later

"""Owned dock events, actual parent/child services and pins; no connected devices."""

# Candidate methods are installed dynamically.
# pylint: disable=no-member

import errno
import os
import queue
import select
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dbus

from daemon.tests import test_dock_candidate as candidate_harness
from daemon.tests.test_dock_transport import TARGET
from openrazer._fake_driver import FakeDevice
from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.hardware.accessory import RazerMouseDockPro
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.misc.dock_candidate import CandidateDockRegistration, CandidateMouseDockPro
from openrazer_daemon.misc.dock_discovery import DockDiscovery, MAX_DOCK_PARENTS
from openrazer_daemon.misc.dock_notifications import DockNotifications
from openrazer_daemon.misc.dock_transport import DockControl, DockTarget


class QuietNotifications(DockNotifications):
    def run(self):
        self._acknowledge()
        self._changed()
        self._stop.wait()


class DockDiscoveryTest(unittest.TestCase):
    def setUp(self):
        candidate_harness.DockCandidateTest.setUp(self)
        self.fake.set('mouse_connected', '1\n')
        self.fake.set('mouse_identity', TARGET.header().decode('ascii') + '\n')
        self.changes = []
        self.manager = DockDiscovery(self.state, self.collection, logger=Mock(), changed=lambda *event: self.changes.append(event), watcher_factory=QuietNotifications)
        for name in ('_publish_dbus', '_unpublish_dbus'):
            patcher = patch.object(DBusService, name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def cleanup(self):
        errors, results = [], []

        def close():
            try:
                results.append(self.manager.close())
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=close)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), 'Dock ownership did not drain')
        self.assertEqual(errors, [])
        self.assertEqual(results, [True])
        candidate_harness.DockCandidateTest.cleanup(self)

    block = staticmethod(candidate_harness.DockCandidateTest.block)

    def register(self):
        identity = self.manager.register(self.epoch, **self.kwargs).result(4)
        self.verify()
        return identity

    def verify(self, code=None):
        future = self.manager.notify(self.epoch)
        self.assertIsNotNone(future)
        if code is None:
            result = future.result(4)
        else:
            with self.assertRaises(OSError) as raised:
                future.result(4)
            self.assertEqual(raised.exception.errno, code)
            result = None
        self.drain_children()
        return result

    def drain_children(self):
        for _ in range(10):
            with self.state.lock:
                workers = list(self.manager.children._workers | self.manager._verifications)
            if not workers:
                return
            for worker in workers:
                worker.join(4)
                self.assertFalse(worker.is_alive())
        self.fail('Verification did not quiesce')

    def test_actual_parent_and_metadata_child_use_independent_pins_and_claims(self):
        parent = self.register()
        child = self.collection['NAGA123'].identity
        entry = self.manager._entries[self.epoch]
        control = self.manager.children._parents[parent.route.device_id].control
        self.assertIsInstance(entry.registration.service, CandidateMouseDockPro)
        self.assertNotEqual(control._io._directory, entry.registration.service._dock_directory)
        self.assertEqual(child.route.parent_serial, 'DOCK123')
        self.assertEqual(self.changes, [(True, parent), (True, child)])
        self.assertEqual(self.collection['NAGA123'].dbus.getTransportInfo()['physical_pid'], 0x00A4)
        self.assertEqual(self.state.claims['DOCK123'], self.epoch)
        self.assertTrue(self.manager.owns(self.state.claims['NAGA123']))

    def test_unknown_retains_child_and_claim_without_false_removal_then_recovers(self):
        self.register()
        child = self.collection['NAGA123'].identity
        claim = self.state.claims['NAGA123']
        self.changes.clear()
        self.fake.set('mouse_connected', '?\n')
        self.verify(errno.EPROTO)
        self.assertTrue(self.collection.is_current(child))
        self.assertIs(self.state.claims['NAGA123'], claim)
        self.assertEqual(self.changes, [])
        with self.assertRaises(dbus.DBusException):
            self.collection['NAGA123'].dbus.getTransportInfo()
        self.fake.set('mouse_connected', '1\n')
        self.verify()
        self.assertTrue(self.collection.is_current(child))
        self.assertEqual(self.changes, [])

    def test_confirmed_down_retires_only_child_and_repeated_up_detects_generation_change(self):
        parent = self.register()
        child = self.collection['NAGA123'].identity
        self.changes.clear()
        target = DockTarget(TARGET.instance, TARGET.generation + 1, TARGET.serial)
        self.fake.set('mouse_identity', target.header().decode('ascii') + '\n')
        self.verify()
        newer = self.collection['NAGA123'].identity
        self.assertGreater(newer.generation, child.generation)
        self.assertEqual(self.changes, [(False, child), (True, newer)])
        self.fake.set('mouse_connected', '0\n')
        self.verify()
        self.assertTrue(self.collection.is_current(parent))
        self.assertNotIn('NAGA123', self.collection)
        self.assertEqual(self.changes[-1], (False, newer))

    def test_event_burst_and_identity_self_notification_coalesce_to_one_followup(self):
        self.register()
        entered, release = threading.Event(), threading.Event()
        original = DockControl.discover
        visits = []

        def discover(control):
            visits.append(control)
            if len(visits) == 1:
                self.block(entered, release)
                self.manager.notify(self.epoch)  # Kernel identity-confirmation notification.
            return original(control)
        with patch.object(DockControl, 'discover', discover):
            first = self.manager.notify(self.epoch)
            try:
                self.assertTrue(entered.wait(2))
                for _ in range(1000):
                    self.assertIs(self.manager.notify(self.epoch), first)
            finally:
                release.set()
            first.result(4)
            self.drain_children()
        self.assertEqual(len(visits), 2)
        self.assertIsNone(self.manager._entries[self.epoch].verifying)

    def test_parent_detach_fences_blocked_child_verification_without_waiting(self):
        parent = self.register()
        child = self.collection['NAGA123'].identity
        entered, release = threading.Event(), threading.Event()
        original = DockControl.discover

        def discover(control):
            self.block(entered, release)
            return original(control)
        with patch.object(DockControl, 'discover', discover):
            verify = self.manager.notify(self.epoch)
            try:
                self.assertTrue(entered.wait(2))
                detached = self.manager.detach(self.epoch)
                self.assertFalse(detached.done())
                self.assertFalse(self.collection.is_current(parent))
                self.assertFalse(self.collection.is_current(child))
                self.assertIn('DOCK123', self.state.claims)
                self.assertIn('NAGA123', self.state.claims)
            finally:
                release.set()
            with self.assertRaises(OSError):
                verify.result(4)
            detached.result(4)
        self.assertEqual(self.state.claims, {})

    def test_child_pin_creation_never_follows_a_reused_parent_path(self):
        original = CandidateMouseDockPro.create_dock_control
        retired = self.path.with_name('old-parent')
        replacements = []

        def control(service, *args):
            self.path.rename(retired)
            replacements.append(FakeDevice('razermousedockpro', serial='OTHER\n', tmp_dir=str(self.path.parent)))
            return original(service, *args)
        try:
            with patch.object(CandidateMouseDockPro, 'create_dock_control', control):
                self.register()
            self.assertIn('NAGA123', self.collection)
            self.assertEqual(replacements[0].get('device_mode', binary=True), b'\0\0')
        finally:
            if replacements:
                replacements[0].close()
            if retired.exists():
                retired.rename(self.path)

    def test_no_automatic_handover_when_a_legacy_receiver_owns_the_mouse_serial(self):
        foreign = Mock()
        self.collection.add('receiver', 'NAGA123', foreign)
        self.manager.register(self.epoch, **self.kwargs).result(4)
        self.verify(errno.EBUSY)
        self.assertIs(self.collection['NAGA123'].dbus, foreign)
        foreign.close.assert_not_called()
        self.assertEqual([identity.serial for added, identity in self.changes if added], ['DOCK123'])

    def test_parent_removal_and_shutdown_are_query_free(self):
        self.register()
        with patch('builtins.open', side_effect=AssertionError('Cleanup query')), patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            self.manager.detach(self.epoch).result(4)
            self.assertTrue(self.manager.close())
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_child_cleanup_failure_keeps_parent_claim_until_explicit_retry(self):
        self.register()
        child = self.manager.children._parents[self.epoch.device_id].child
        fail = [True]

        def unpublish():
            if fail[0]:
                raise OSError(errno.EBUSY, 'Held child object')
        child._construction_resources.callbacks[-1] = unpublish
        try:
            with self.assertRaises(OSError):
                self.manager.detach(self.epoch).result(4)
            self.assertTrue(self.manager.owns(self.epoch))
            self.assertIn('DOCK123', self.state.claims)
            self.assertIs(self.state.quarantined[child.epoch], child)
        finally:
            fail[0] = False
        self.manager.detach(self.epoch).result(4)
        self.assertEqual(self.state.claims, {})

    def test_worker_creation_and_start_failures_leave_epoch_retryable(self):
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.dock_discovery.threading.' + name, side_effect=RuntimeError('No discovery worker')):
                with self.assertRaisesRegex(RuntimeError, 'No discovery worker'):
                    self.manager.register(self.epoch, **self.kwargs).result(3)
            self.assertTrue(self.state.current(self.epoch))
            self.assertFalse(self.manager.owns(self.epoch))
            self.assertEqual(self.state.workers, set())
        self.register()

    def test_watcher_factory_failure_releases_parent_and_notification_fd(self):
        self.manager._watcher_factory = Mock(side_effect=RuntimeError('No watcher'))
        with self.assertRaisesRegex(RuntimeError, 'No watcher'):
            self.manager.register(self.epoch, **self.kwargs).result(4)
        self.assertEqual(self.state.claims, {})
        self.assertFalse(self.manager.owns(self.epoch))

    def test_completed_registration_callback_is_owned_and_cannot_close_its_manager(self):
        entered, release, callback_done = threading.Event(), threading.Event(), threading.Event()
        original = CandidateDockRegistration.execute
        errors = []

        def execute(registration, **kwargs):
            self.block(entered, release)
            return original(registration, **kwargs)

        def callback(_future):
            try:
                self.assertIn(threading.current_thread(), self.manager._workers)
                self.assertFalse(self.state.lock._is_owned())
                with self.assertRaises(RuntimeError):
                    self.manager.close()
            except BaseException as error:
                errors.append(error)
            finally:
                callback_done.set()
        with patch.object(CandidateDockRegistration, 'execute', execute):
            future = self.manager.register(self.epoch, **self.kwargs)
            future.add_done_callback(callback)
            self.assertTrue(entered.wait(2))
            release.set()
            future.result(4)
            self.assertTrue(callback_done.wait(2))
        self.assertEqual(errors, [])

    def test_registration_bound_and_legacy_route_collision_never_evict(self):
        self.manager._entries.update({object(): SimpleNamespace(epoch=SimpleNamespace(device_id=str(index))) for index in range(MAX_DOCK_PARENTS)})
        try:
            with self.assertRaises(OSError) as raised:
                self.manager.register(self.epoch, **self.kwargs).result(3)
            self.assertEqual(raised.exception.errno, errno.EBUSY)
        finally:
            self.manager._entries.clear()
        self.collection.add(self.epoch.device_id, 'OTHER', Mock())
        with self.assertRaises(OSError):
            self.manager.register(self.epoch, **self.kwargs).result(3)
        self.assertIn('OTHER', self.collection)

    def test_detach_during_watcher_construction_waits_setup_before_releasing_claim(self):
        entered, release = threading.Event(), threading.Event()
        descriptors = []

        def factory(descriptor, changed):
            descriptors.append(descriptor)
            self.block(entered, release)
            return QuietNotifications(descriptor, changed)
        self.manager._watcher_factory = factory
        future = self.manager.register(self.epoch, **self.kwargs)
        try:
            self.assertTrue(entered.wait(2))
            detached = self.manager.detach(self.epoch)
            self.assertFalse(detached.done())
            self.assertIs(self.state.claims['DOCK123'], self.epoch)
            os.fstat(descriptors[0])
        finally:
            release.set()
        with self.assertRaises(OSError):
            future.result(4)
        detached.result(4)
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(self.state.claims, {})

    def test_watcher_thread_start_failure_rolls_back_every_owned_descriptor(self):
        original = threading.Thread.start

        def start(worker):
            if worker.name == 'razer-dock-notifications':
                raise RuntimeError('No watcher thread')
            return original(worker)
        with patch('threading.Thread.start', start):
            with self.assertRaisesRegex(RuntimeError, 'No watcher thread'):
                self.manager.register(self.epoch, **self.kwargs).result(4)
        self.assertFalse(self.manager.owns(self.epoch))
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_raw_constructor_quarantine_is_not_retried_until_explicit_detach(self):
        original = CandidateMouseDockPro._close_dock_directory
        calls, fail = [], [True]

        def close(service):
            calls.append(True)
            if fail[0]:
                raise OSError(errno.EBUSY, 'Held raw pin')
            original(service)
        with patch.object(CandidateMouseDockPro, '_close_dock_directory', close), patch.object(CandidateMouseDockPro, 'restore_brightness', side_effect=RuntimeError('Late constructor failure')):
            try:
                with self.assertRaisesRegex(RuntimeError, 'Late constructor failure'):
                    self.manager.register(self.epoch, **self.kwargs).result(4)
                self.assertEqual(len(calls), 1)
                self.assertTrue(self.manager.owns(self.epoch))
                self.assertIn('DOCK123', self.state.claims)
            finally:
                fail[0] = False
            with patch('builtins.open', side_effect=AssertionError('Raw cleanup query')):
                self.manager.detach(self.epoch).result(4)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.state.claims, {})

    def test_begin_close_is_query_free_and_fences_watchers_children_and_parent(self):
        self.register()
        watcher = self.manager._entries[self.epoch].watcher
        with self.state.lock, patch('builtins.open', side_effect=AssertionError('Fence query')):
            self.manager.begin_close()
        self.assertTrue(watcher._stop.is_set())
        self.assertEqual(self.collection.serials(), [])
        self.assertIsNone(self.manager.notify(self.epoch))

    def test_stale_detach_preserves_new_parent_epoch_identity_and_claim(self):
        parent = self.register()
        with self.state.lock:
            self.state.retire(self.epoch.device_id)
            newer_epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            del self.collection[parent.route.device_id]
            self.collection.add(parent.route.device_id, 'FOREIGN', Mock())
            newer = self.collection['FOREIGN'].identity
            self.state.claims['FOREIGN'] = newer_epoch
            newer_epoch.serial = 'FOREIGN'
        self.manager.detach(self.epoch).result(4)
        self.assertTrue(self.state.current(newer_epoch))
        self.assertTrue(self.collection.is_current(newer))
        self.assertIs(self.state.claims['FOREIGN'], newer_epoch)
        self.state.release_claim(newer_epoch)

    def test_verification_worker_failure_completes_without_callback_exception_or_retry_loop(self):
        self.register()
        original = threading.Thread.start

        def start(worker):
            if worker.name == 'razer-dock-lifecycle':
                raise RuntimeError('No verification worker')
            return original(worker)
        with patch('threading.Thread.start', start):
            with self.assertRaisesRegex(RuntimeError, 'No verification worker'):
                self.manager.notify(self.epoch).result(4)
        self.drain_children()
        self.assertIsNone(self.manager._entries[self.epoch].verifying)
        self.verify()

    def test_verification_admission_and_dirty_bit_are_held_through_future_callbacks(self):
        self.register()
        reading, release_read, entered, release_callback = (threading.Event() for _ in range(4))
        original = DockControl.discover
        visits, errors = [], []

        def discover(control):
            visits.append(True)
            if len(visits) == 1:
                self.block(reading, release_read)
            return original(control)

        def callback(_future):
            entered.set()
            try:
                self.assertIn(threading.current_thread(), self.manager._verifications)
                self.assertFalse(self.state.lock._is_owned())
                with self.assertRaises(RuntimeError):
                    self.manager.close()
                if not release_callback.wait(4):
                    raise RuntimeError('Missing verification callback release')
            except BaseException as error:
                errors.append(error)
        with patch.object(DockControl, 'discover', discover):
            first = self.manager.notify(self.epoch)
            first.add_done_callback(callback)
            try:
                self.assertTrue(reading.wait(2))
                release_read.set()
                self.assertTrue(entered.wait(2))
                for _ in range(1000):
                    self.assertIs(self.manager.notify(self.epoch), first)
                self.assertEqual(len(visits), 1)
                self.assertEqual(len(self.manager._verifications), 1)
            finally:
                release_read.set()
                release_callback.set()
            self.drain_children()
        self.assertEqual(errors, [])
        self.assertEqual(len(visits), 2)


class DockNotificationsTest(unittest.TestCase):
    def test_only_passive_reads_duplicate_events_and_timeouts_never_query_identity(self):
        events = queue.Queue()
        changed, reads = [], []
        watcher = DockNotifications(123, lambda: changed.append(True), poll_factory=lambda: poll)
        poll = Mock()

        def polling(_timeout):
            value = events.get(timeout=2)
            if value is None:
                watcher.request_stop()
                return []
            return value
        poll.poll.side_effect = polling
        for event in ([], [(123, select.POLLPRI)], [(123, select.POLLPRI)], None):
            events.put(event)
        with patch('os.lseek'), patch('os.read', side_effect=lambda *_args: reads.append(True) or b'1\n'), patch('builtins.open', side_effect=AssertionError('Live file open')):
            watcher.run()
        self.assertEqual(len(changed), 3)
        self.assertEqual(len(reads), 3)
        poll.register.assert_called_once_with(123, select.POLLPRI | select.POLLERR | select.POLLHUP)

    def test_unknown_acknowledgement_and_hangup_request_verification_without_false_down(self):
        poll = Mock()
        poll.poll.return_value = [(123, select.POLLHUP)]
        changed = Mock()
        watcher = DockNotifications(123, changed, poll_factory=lambda: poll)
        with patch('os.lseek'), patch('os.read', side_effect=OSError(errno.ENODATA, 'Unknown')):
            watcher.run()
        self.assertEqual(changed.call_count, 2)

    def test_stop_and_close_before_start_are_query_free_and_close_only_owned_fd(self):
        watcher = DockNotifications(123, Mock())
        with patch('os.read', side_effect=AssertionError('Stop query')), patch('os.close') as close:
            watcher.request_stop()
            watcher.close()
            watcher.close()
        close.assert_called_once_with(123)


class DockDaemonTest(unittest.TestCase):
    manager: DockDiscovery
    cleanup = DockDiscoveryTest.cleanup
    register = DockDiscoveryTest.register
    verify = DockDiscoveryTest.verify
    drain_children = DockDiscoveryTest.drain_children
    block = staticmethod(DockDiscoveryTest.block)

    def setUp(self):
        DockDiscoveryTest.setUp(self)
        self.assertTrue(self.manager.close())
        self.daemon = object.__new__(RazerDaemon)
        self.daemon.logger = Mock()
        self.daemon._razer_devices = self.collection
        self.daemon._config, self.daemon._persistence = self.config, self.persistence
        self.daemon._test_dir = str(self.path.parent)
        self.daemon._device_classes = [RazerMouseDockPro]
        self.daemon._unknown_serial_counter = {}
        self.daemon._candidate_docks_requested = True
        self.daemon._init_device_lifecycle()
        self.state = self.daemon._lifecycle
        self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        self.device = SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path))
        self.manager = self.daemon._candidate_dock_discovery
        self.manager._watcher_factory = QuietNotifications
        self.daemon.device_added, self.daemon.device_removed = Mock(), Mock()
        self.callbacks = queue.Queue()
        patcher = patch('openrazer_daemon.daemon.GLib.idle_add', self.callbacks.put)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_deferred_startup_and_signals_are_coalesced_and_dispatched_off_worker(self):
        entered, release = threading.Event(), threading.Event()
        original = CandidateDockRegistration.execute

        def execute(registration, **kwargs):
            self.block(entered, release)
            return original(registration, **kwargs)
        with patch.object(CandidateDockRegistration, 'execute', execute):
            self.daemon._load_devices(first_run=True)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.collection.serials(), [])
            finally:
                release.set()
            self.manager.register(self.epoch, **self.kwargs).result(4)
        self.verify()
        self.daemon.device_added.assert_not_called()
        self.callbacks.get(timeout=2)()
        self.assertEqual(self.daemon.device_added.call_count, 2)
        self.assertTrue(self.callbacks.empty())

    def test_actual_removal_never_uses_legacy_close_or_persistence(self):
        self.daemon._dispatch_device(self.device, []).result(4)
        self.verify()
        self.callbacks.get(timeout=2)()
        with patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')), patch.object(self.daemon, '_write_persistence', side_effect=AssertionError('Legacy sampling')):
            self.daemon._remove_device(self.device).result(4)
        self.callbacks.get(timeout=2)()
        self.assertEqual(self.daemon.device_removed.call_count, 2)

    def test_unknown_has_no_signal_and_generation_change_emits_transport_pair(self):
        self.register()
        self.callbacks.get(timeout=2)()
        self.daemon.device_added.reset_mock()
        self.fake.set('mouse_connected', '?\n')
        self.verify(errno.EPROTO)
        self.assertTrue(self.callbacks.empty())
        self.fake.set('mouse_connected', '1\n')
        target = DockTarget(TARGET.instance, TARGET.generation + 1, TARGET.serial)
        self.fake.set('mouse_identity', target.header().decode('ascii') + '\n')
        self.verify()
        self.callbacks.get(timeout=2)()
        self.daemon.device_removed.assert_called_once_with()
        self.daemon.device_added.assert_called_once_with()

    def test_logical_child_is_excluded_from_legacy_physical_device_loops(self):
        self.register()
        child = self.collection['NAGA123'].dbus
        self.daemon.sync_effects(True)
        self.assertTrue(self.daemon.get_sync_effects())
        self.daemon.suspend_devices()
        self.daemon.resume_devices()
        path = self.path.parent / 'legacy-persistence'
        self.daemon._write_persistence(str(path), list(self.collection))
        self.assertNotIn('NAGA123', self.persistence)
        self.assertFalse(hasattr(child, 'effect_sync'))
        with patch.object(child, 'notify', side_effect=AssertionError('Logical effect propagation')):
            self.collection.notify(None, ('effect', None, 'setSpectrum'))

    def test_quit_fences_watcher_and_child_before_shared_worker_joins(self):
        self.register()
        self.daemon._main_loop, self.daemon._udev_observer = Mock(), Mock()
        self.daemon._persistence_file = None
        self.daemon.write_persistence = Mock()
        with patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            self.daemon.quit(None)
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_default_dock_activation_is_closed_and_no_cli_flag_is_added(self):
        self.daemon._candidate_docks_requested = False
        with patch('openrazer_daemon.misc.dock_discovery.DockDiscovery', side_effect=AssertionError('Default activation')):
            self.daemon._init_device_lifecycle()
        self.assertIsNone(self.daemon._candidate_dock_discovery)

    def test_retired_before_glib_dispatch_never_emits_a_stale_added_or_false_removed(self):
        self.register()
        self.manager.detach(self.epoch).result(4)
        self.callbacks.get(timeout=2)()
        self.assertTrue(self.callbacks.empty())
        self.daemon.device_added.assert_not_called()
        self.daemon.device_removed.assert_not_called()

    def test_equal_looking_stale_signal_identity_cannot_remove_live_announcement(self):
        self.register()
        self.callbacks.get(timeout=2)()
        identity = self.collection['NAGA123'].identity
        clone = type(identity)(identity.route, identity.serial, identity.generation)
        self.daemon.device_added.reset_mock()
        self.daemon._candidate_devices_changed(False, clone)
        self.daemon._candidate_devices_changed(True, clone)
        self.callbacks.get(timeout=2)()
        self.daemon.device_added.assert_not_called()
        self.daemon.device_removed.assert_not_called()
        self.assertIs(self.daemon._candidate_dock_announced[identity.route.device_id], identity)

    def test_dock_opt_in_requires_a_real_boolean_before_initialization(self):
        with self.assertRaises(ValueError):
            RazerDaemon(_candidate_docks=1)
