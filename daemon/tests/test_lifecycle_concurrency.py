# SPDX-License-Identifier: GPL-2.0-or-later

"""Barrier-driven lifecycle races; no bus, HID, or real device access."""

import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.device import DeviceCollection


class LifecycleConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.daemon = object.__new__(RazerDaemon)
        self.daemon._razer_devices = DeviceCollection()
        self.daemon._init_device_lifecycle()
        self.daemon._config = Mock()
        self.daemon._persistence = Mock()
        self.daemon._persistence_file = None
        self.daemon._test_dir = None
        self.daemon._unknown_serial_counter = {}
        self.daemon._udev_collection_lock = threading.Lock()
        self.daemon._collecting_udev = False
        self.daemon._collecting_udev_devices = []
        self.daemon.logger = Mock()
        self.daemon.device_added = Mock()
        self.daemon.device_removed = Mock()
        self.daemon._main_loop = Mock()
        self.daemon._udev_observer = Mock()
        self.daemon.resume_devices = Mock()
        self.daemon.write_persistence = Mock()
        self.first = SimpleNamespace(sys_name='0003:1532:00E8.0001', sys_path='/fake/first', action='add', device_path='/fake/first')
        self.second = SimpleNamespace(sys_name='0003:1532:00E7.0002', sys_path='/fake/second', action='add', device_path='/fake/second')
        self.device_class = Mock()
        self.device_class.match.return_value = True
        self.daemon._device_classes = [self.device_class]
        self.errors = []
        self.threads = []

    def candidate(self, serial):
        device = Mock()
        device.get_serial.return_value = serial
        return device

    def spawn(self, callback, *args):
        def run():
            try:
                callback(*args)
            except BaseException as error:
                self.errors.append(error)
        thread = threading.Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return thread

    def drain(self):
        for thread in self.threads:
            thread.join(3)
            self.assertFalse(thread.is_alive(), 'Lifecycle race failed to drain')
        self.assertEqual(self.errors, [])

    def test_slow_constructor_does_not_block_unrelated_device(self):
        entered, release, other_done = threading.Event(), threading.Event(), threading.Event()

        def factory(**kwargs):
            if kwargs['device_path'] == self.first.sys_path:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing test release')
                return self.candidate('FIRST')
            return self.candidate('SECOND')

        self.device_class.side_effect = factory
        self.spawn(self.daemon._add_device, self.first)
        try:
            self.assertTrue(entered.wait(2))

            def other():
                self.daemon._add_device(self.second)
                other_done.set()
            self.spawn(other)
            progressed = other_done.wait(1)
        finally:
            release.set()
            self.drain()
        self.assertTrue(progressed, 'Unrelated registration waited for a constructor lock')
        self.assertCountEqual(self.daemon._razer_devices.serials(), ['FIRST', 'SECOND'])

    def test_remove_during_constructor_cancels_without_publishing_late_result(self):
        entered, release, removed = threading.Event(), threading.Event(), threading.Event()
        candidate = self.candidate('FIRST')

        def factory(**kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
            return candidate

        self.device_class.side_effect = factory
        self.spawn(self.daemon._add_device, self.first)
        try:
            self.assertTrue(entered.wait(2))

            def remove():
                self.daemon._remove_device(self.first)
                removed.set()
            self.spawn(remove)
            cancelled_promptly = removed.wait(1)
        finally:
            release.set()
            self.drain()
        self.assertTrue(cancelled_promptly, 'Removal waited behind unavailable constructor I/O')
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.daemon.device_added.assert_not_called()
        candidate.close.assert_called_once_with()
        candidate.remove_from_connection.assert_called_once_with()

    def test_shutdown_drains_inflight_constructor_and_fences_publication(self):
        entered, release = threading.Event(), threading.Event()
        candidate = self.candidate('FIRST')

        def factory(**kwargs):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
            return candidate

        self.device_class.side_effect = factory
        self.spawn(self.daemon._add_device, self.first)
        try:
            self.assertTrue(entered.wait(2))
            quitter = self.spawn(self.daemon.quit, None)
            self.assertTrue(self.daemon._lifecycle.stop_event.wait(1))
            self.assertTrue(quitter.is_alive(), 'Shutdown must own and drain in-flight work')
            self.assertTrue(self.daemon._device_lock.acquire(timeout=1))
            self.daemon._device_lock.release()
        finally:
            release.set()
            self.drain()
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.assertEqual(self.daemon._lifecycle.inflight, {})
        self.daemon.device_added.assert_not_called()
        candidate.close.assert_called_once_with()

    @patch('openrazer_daemon.daemon.os.path.exists', return_value=True)
    def test_removed_event_cannot_be_resurrected_by_delayed_collector(self, exists):
        with patch('openrazer_daemon.daemon.threading.Thread'):
            self.daemon._udev_input_event(self.first)
        self.daemon._remove_device(self.first)
        with patch.object(self.daemon._lifecycle.stop_event, 'wait', return_value=False):
            self.daemon._collecting_udev_method(self.first)
        self.device_class.assert_not_called()
        self.assertEqual(len(self.daemon._razer_devices), 0)

    @patch('openrazer_daemon.daemon.threading.Timer')
    def test_stale_retry_cannot_consume_replugged_generation(self, timer):
        from openrazer_daemon.hardware.device_base import DeviceNotReadyError
        self.device_class.side_effect = DeviceNotReadyError('sleeping')
        self.daemon._add_device(self.first)
        callback, arguments = timer.call_args.args[1], timer.call_args.kwargs['args']
        self.daemon._remove_device(self.first)
        self.device_class.side_effect = None
        self.device_class.return_value = self.candidate('NEW')
        self.daemon._add_device(self.first)
        callback(*arguments)
        self.assertEqual(self.daemon._razer_devices.serials(), ['NEW'])
        self.assertEqual(self.device_class.call_count, 2)

    @patch('openrazer_daemon.daemon.threading.Timer')
    def test_serial_collision_preserves_owner_and_retries_rejected_route(self, timer):
        first, second = self.candidate('SAME'), self.candidate('SAME')
        self.device_class.side_effect = [first, second]
        self.daemon._add_device(self.first)
        original = self.daemon._razer_devices['SAME'].identity
        self.daemon._add_device(self.second)
        self.assertTrue(self.daemon._razer_devices.is_current(original))
        self.assertEqual(len(self.daemon._razer_devices), 1)
        first.close.assert_not_called()
        second.close.assert_called_once_with()
        self.assertIn(self.second.sys_name, self.daemon._pending_device_retries)

    def test_close_failure_still_unpublishes_removes_and_notifies(self):
        candidate = self.candidate('FIRST')
        self.device_class.return_value = candidate
        self.daemon._add_device(self.first)
        candidate.close.side_effect = OSError('gone')
        self.daemon._remove_device(self.first)
        candidate.remove_from_connection.assert_called_once_with()
        self.assertEqual(len(self.daemon._razer_devices), 0)
        self.daemon.device_removed.assert_called_once_with()

    def test_slow_close_does_not_block_unrelated_registration(self):
        entered, release, other_done = threading.Event(), threading.Event(), threading.Event()
        first = self.candidate('FIRST')
        self.device_class.side_effect = [first, self.candidate('SECOND')]
        self.daemon._add_device(self.first)

        def close():
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
        first.close.side_effect = close
        self.spawn(self.daemon._remove_device, self.first)
        try:
            self.assertTrue(entered.wait(2))

            def other():
                self.daemon._add_device(self.second)
                other_done.set()
            self.spawn(other)
            progressed = other_done.wait(1)
        finally:
            release.set()
            self.drain()
        self.assertTrue(progressed, 'Unrelated registration waited for teardown I/O')
        self.assertEqual(self.daemon._razer_devices.serials(), ['SECOND'])

    @patch('openrazer_daemon.daemon.threading.Timer')
    def test_failed_timer_start_releases_retry_ownership(self, timer):
        from openrazer_daemon.hardware.device_base import DeviceNotReadyError
        self.device_class.side_effect = DeviceNotReadyError('sleeping')
        timer.return_value.start.side_effect = RuntimeError('cannot start')
        with self.assertRaisesRegex(RuntimeError, 'cannot start'):
            self.daemon._add_device(self.first)
        self.assertEqual(self.daemon._pending_device_retries, {})
        self.assertEqual(self.daemon._lifecycle.workers, set())
        self.assertEqual(self.daemon._lifecycle.inflight, {})

    @patch('openrazer_daemon.daemon.threading.Timer')
    def test_failed_unpublish_quarantines_serial_until_shutdown_can_release_it(self, timer):
        first, second = self.candidate('SAME'), self.candidate('SAME')
        self.device_class.side_effect = [first, second]
        self.daemon._add_device(self.first)
        first.remove_from_connection.side_effect = OSError('detach failed')
        self.daemon._remove_device(self.first)
        self.assertEqual(len(self.daemon._lifecycle.quarantined), 1)
        self.assertIn('SAME', self.daemon._lifecycle.claims)
        self.daemon._add_device(self.second)
        self.assertEqual(len(self.daemon._razer_devices), 0)
        second.close.assert_called_once_with()
        first.remove_from_connection.side_effect = None
        self.daemon.quit(None)
        self.assertEqual(self.daemon._lifecycle.quarantined, {})
        self.assertEqual(self.daemon._lifecycle.claims, {})

    def test_shutdown_also_drains_already_detached_teardown(self):
        entered, release = threading.Event(), threading.Event()
        first = self.candidate('FIRST')
        self.device_class.return_value = first
        self.daemon._add_device(self.first)

        def close():
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
        first.close.side_effect = close
        self.spawn(self.daemon._remove_device, self.first)
        try:
            self.assertTrue(entered.wait(2))
            quitter = self.spawn(self.daemon.quit, None)
            self.assertTrue(self.daemon._lifecycle.stop_event.wait(1))
            self.assertTrue(quitter.is_alive())
            self.assertEqual(len(self.daemon._razer_devices), 0)
        finally:
            release.set()
            self.drain()
        self.assertEqual(self.daemon._lifecycle.inflight, {})

    def test_replug_waits_for_cancelled_constructor_and_only_publishes_new_generation(self):
        entered, release = threading.Event(), threading.Event()
        old, new = self.candidate('SAME'), self.candidate('SAME')

        def factory(**kwargs):
            if not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing test release')
                return old
            return new
        self.device_class.side_effect = factory
        self.spawn(self.daemon._add_device, self.first)
        try:
            self.assertTrue(entered.wait(2))
            self.daemon._remove_device(self.first)
            self.spawn(self.daemon._add_device, self.first)
        finally:
            release.set()
            self.drain()
        self.assertIs(self.daemon._razer_devices['SAME'].dbus, new)
        old.close.assert_called_once_with()
        new.close.assert_not_called()
        self.daemon.device_added.assert_called_once_with()

    @patch('openrazer_daemon.daemon.os.path.exists', return_value=True)
    def test_collected_batch_does_not_serialize_unrelated_constructors(self, exists):
        entered, release, other_done = threading.Event(), threading.Event(), threading.Event()
        self.first.sys_path = '/fake/z-first'

        def factory(**kwargs):
            if kwargs['device_path'] == self.first.sys_path:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing test release')
                return self.candidate('FIRST')
            return self.candidate('SECOND')

        def added():
            if 'SECOND' in self.daemon._razer_devices:
                other_done.set()

        self.device_class.side_effect = factory
        self.daemon.device_added.side_effect = added
        self.daemon._collecting_udev_devices = [self.first, self.second]
        try:
            with patch.object(self.daemon._lifecycle.stop_event, 'wait', return_value=False):
                self.daemon._collecting_udev_method(self.first)
            self.assertTrue(entered.wait(2))
            progressed = other_done.wait(1)
        finally:
            release.set()
            self.daemon.quit(None)
        self.assertTrue(progressed, 'The collector serialized unrelated constructors')
        self.assertEqual(self.daemon._lifecycle.discovery_workers, {})

    @patch('openrazer_daemon.daemon.threading.Thread')
    def test_failed_discovery_worker_start_releases_ownership(self, worker):
        worker.return_value.start.side_effect = RuntimeError('start failed')
        with self.assertRaisesRegex(RuntimeError, 'start failed'):
            self.daemon._dispatch_device(self.first, [])
        self.assertEqual(self.daemon._lifecycle.discovery_workers, {})
        self.assertEqual(self.daemon._lifecycle.workers, set())

    @patch('openrazer_daemon.daemon.threading.Thread')
    def test_duplicate_dispatch_keeps_one_worker_per_generation(self, worker):
        self.daemon._dispatch_device(self.first, [])
        self.daemon._dispatch_device(self.first, [])
        worker.return_value.start.assert_called_once_with()

    def test_signal_failure_after_commit_does_not_release_live_serial_claim(self):
        candidate = self.candidate('FIRST')
        self.device_class.return_value = candidate
        self.daemon.device_added.side_effect = RuntimeError('signal failed')
        with self.assertRaisesRegex(RuntimeError, 'signal failed'):
            self.daemon._add_device(self.first)
        self.assertIs(self.daemon._razer_devices['FIRST'].dbus, candidate)
        self.assertIn('FIRST', self.daemon._lifecycle.claims)
        candidate.close.assert_not_called()
