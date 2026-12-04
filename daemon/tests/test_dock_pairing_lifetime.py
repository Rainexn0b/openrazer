# SPDX-License-Identifier: GPL-2.0-or-later

"""Deterministic cancellation/completion/start/close races; no timing sleeps."""

from contextlib import contextmanager
import errno
import threading
import unittest
from unittest.mock import patch

from daemon.tests.dock_pairing_fakes import Harness, IDLE, SCANNING, RESULTS, VERIFIED, UNCERTAIN, barrier
from openrazer_daemon.misc.dock_pairing_types import PairingError


THREAD = threading.Thread
THREAD_PATH = 'openrazer_daemon.misc.dock_pairing.threading.Thread'


class DockPairingLifetimeTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self)
        self.expected_cleanup_error = None
        self.addCleanup(self.cleanup)

    def cleanup(self):
        if self.expected_cleanup_error:
            self.assertIs(self.error('Unavailable', self.h.owner.close), self.expected_cleanup_error)
        else:
            self.h.owner.close()
        self.assertEqual(list(self.h.io.script), [])

    def error(self, code, function, *args):
        with self.assertRaises(PairingError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def test_queued_future_cannot_cancel_or_deliver_callbacks_outside_owned_worker(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)

        def deferred(**kwargs):
            target = kwargs.pop('target')
            return THREAD(target=lambda: (hold(), target()), **kwargs)

        with patch(THREAD_PATH, side_effect=deferred):
            future = self.h.request('refresh')
        self.assertTrue(entered.wait(2))
        seen = []
        future.add_done_callback(lambda done: seen.append((self.h.active, 'cancelled' if done.cancelled() else done.exception().code)))
        self.assertFalse(future.cancel())
        self.assertEqual(seen, [])
        self.h.request('cancel')
        self.assertTrue(self.h.owner.snapshot().busy)
        self.error('Busy', self.h.request, 'refresh')
        release.set()
        self.error('Uncertain', self.h.finish, future)
        self.assertEqual(seen, [(1, 'Uncertain')])
        self.assertEqual((self.h.owner.snapshot().phase, self.h.owner.snapshot().busy), ('uncertain', False))
        self.assertEqual(self.h.io.calls, [])
        self.assertEqual(self.h.active, 0)

    def test_cancel_before_topology_and_dispatch_prevents_io(self):
        self.h.refresh()
        entered, release, hold = barrier()
        self.addCleanup(release.set)

        @contextmanager
        def delayed():
            with self.h.operation():
                hold()
                yield

        self.h.owner._operation = delayed
        future = self.h.request('scan', True)
        self.assertTrue(entered.wait(2))
        self.h.request('cancel')
        release.set()
        self.error('Uncertain', self.h.finish, future)
        self.assertEqual(len(self.h.io.calls), 1)
        self.assertEqual(self.h.topology_calls, 0)

    def test_cancel_while_waiting_for_scan_results_does_not_issue_a_poll(self):
        self.h.refresh()
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.owner._wait = lambda _event, _seconds: hold()
        self.h.scan_script(SCANNING)
        future = self.h.request('scan', True)
        self.assertTrue(entered.wait(2))
        self.h.request('cancel')
        release.set()
        self.error('Uncertain', self.h.finish, future)
        self.assertEqual([name for _, name, _ in self.h.io.calls], ['pairing_state', 'pairing_scan', 'pairing_state'])

    def test_scan_polling_is_bounded_even_if_clock_does_not_advance(self):
        self.h.owner._clock = lambda: 0
        self.h.owner._wait = lambda _event, _seconds: None
        self.h.refresh()
        self.h.scan_script(SCANNING)
        for _ in range(150):
            self.h.io.step('read', 'pairing_state', SCANNING)
        self.error('Uncertain', self.h.finish, self.h.request('scan', True))
        self.assertEqual(len(self.h.io.calls), 153)
        self.assertEqual(sum(operation == 'write' for operation, _, _ in self.h.io.calls), 1)

    def test_scan_deadline_does_not_query_after_expiry(self):
        self.h.refresh()
        clock = [0]
        self.h.owner._clock = lambda: clock[0]
        self.h.owner._wait = lambda _event, _seconds: clock.__setitem__(0, 15)
        self.h.scan_script(SCANNING)
        self.error('Uncertain', self.h.finish, self.h.request('scan', True))
        self.assertEqual(clock[0], 15)

    def test_completed_scan_requires_cached_results_not_elapsed_time(self):
        self.h.refresh()
        self.h.owner._wait = lambda _event, _seconds: None
        self.h.scan_script(SCANNING)
        self.h.io.step('read', 'pairing_state', SCANNING)
        self.h.io.step('read', 'pairing_state', RESULTS)
        self.assertEqual(self.h.finish(self.h.request('scan', True)).candidates, (0xe8,))
        self.assertEqual(len(self.h.io.calls), 5)

    def test_scan_failure_reconcile_refreshes_token_only_by_explicit_request(self):
        self.h.refresh()
        self.h.io.step('write', 'pairing_scan', OSError(errno.ETIMEDOUT, 'private'))
        self.error('Uncertain', self.h.finish, self.h.request('scan', True))
        self.assertEqual(len(self.h.io.calls), 2)
        self.h.io.step('read', 'pairing_state', UNCERTAIN)
        self.h.io.step('write', 'pairing_reconcile', b'1:17:24\n')
        self.h.io.step('read', 'pairing_state', b'1:17:25:0:0:0:-\n')
        self.assertEqual(self.h.finish(self.h.request('reconcile')).phase, 'idle')
        self.assertEqual(sum(name == 'pairing_scan' for _, name, _ in self.h.io.calls), 1)

    def test_refresh_cannot_adopt_unknown_verified_identity_or_replacement_instance(self):
        self.h.refresh(VERIFIED)
        self.assertEqual((self.h.owner.snapshot().phase, self.h.owner.snapshot().serial), ('uncertain', ''))
        self.h.io.step('read', 'pairing_state', b'1:18:24:0:0:0:-\n')
        self.error('StaleRegistration', self.h.finish, self.h.request('refresh'))
        self.assertEqual(self.h.owner._kernel.instance, 17)

    def test_refresh_retains_only_previously_verified_unchanged_observation(self):
        self.h.results()
        self.h.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
        self.h.io.step('read', 'pairing_state', VERIFIED)
        self.h.finish(self.h.request('pair', 0xe8, True))
        self.assertEqual(self.h.refresh(VERIFIED).phase, 'verified')
        self.assertEqual(self.h.refresh(b'1:17:24:5:0:32:OTHER123\n').phase, 'uncertain')
        self.assertEqual(self.h.owner.snapshot().serial, '')

    def test_completion_wins_cancel_only_after_commit_and_self_close_cannot_drain(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.io.step('read', 'pairing_state', lambda _: (hold(), IDLE)[1])
        future = self.h.request('refresh')
        self.assertTrue(entered.wait(2))
        seen = []

        def callback(done):
            self.h.unlocked()
            seen.append(self.h.request('cancel').phase)
            self.assertEqual(done.result().phase, 'idle')
            with self.assertRaises(RuntimeError):
                self.h.owner.close()

        future.add_done_callback(callback)
        release.set()
        self.h.finish(future)
        self.assertEqual(seen, ['idle'])
        self.assertEqual(self.h.owner.snapshot().phase, 'idle')
        self.assertFalse(self.h.owner._retired)

    def test_thread_constructor_failure_is_terminal_but_query_free_cleanup_is_safe(self):
        with patch(THREAD_PATH, side_effect=KeyboardInterrupt()):
            self.error('Unavailable', self.h.request, 'refresh')
        self.assertEqual((self.h.owner.snapshot().phase, self.h.owner.snapshot().busy), ('unavailable', False))
        self.h.owner.close()
        self.assertEqual(self.h.io.closes, 1)
        self.assertEqual(self.h.io.calls, [])

    def test_start_raises_before_or_after_native_start_never_releases_an_uncertain_pin(self):
        for native_started in (False, True):
            h = Harness(self)
            escaped = []

            def start(worker):
                if native_started:
                    original_start(worker)
                raise KeyboardInterrupt()

            original_start = THREAD.start
            with patch.object(THREAD, 'start', start), patch('threading.excepthook', escaped.append):
                self.error('Unavailable', h.request, 'refresh')
                if h.owner._worker.ident is not None:
                    h.owner._worker.join(3)
                    self.assertFalse(h.owner._worker.is_alive())
            error = self.error('Unavailable', h.owner.close)
            self.assertIs(self.error('Unavailable', h.owner.close), error)
            self.assertEqual(h.io.closes, 0)
            self.assertEqual(h.io.calls, [])
            self.assertTrue(h.owner.snapshot().busy)
            self.assertEqual(escaped, [])

    def test_late_native_entry_after_start_failure_does_not_reenter_completed_future(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)

        def late(**kwargs):
            target = kwargs.pop('target')
            worker = THREAD(target=lambda: (hold(), target()), **kwargs)
            original_start = worker.start

            def start():
                original_start()
                if not entered.wait(2):
                    raise AssertionError('Native test worker did not enter')
                raise KeyboardInterrupt()

            worker.start = start
            return worker

        with patch(THREAD_PATH, side_effect=late):
            self.error('Unavailable', self.h.request, 'refresh')
        with self.assertNoLogs('concurrent.futures', level='WARNING'):
            release.set()
            self.h.owner._worker.join(3)
        self.assertFalse(self.h.owner._worker.is_alive())
        self.expected_cleanup_error = self.error('Unavailable', self.h.owner.close)
        self.assertEqual(self.h.io.closes, 0)
        self.assertEqual(self.h.io.calls, [])

    def test_callback_baseexception_is_retained_not_an_unowned_thread_failure(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.io.step('read', 'pairing_state', lambda _: (hold(), IDLE)[1])
        future = self.h.request('refresh')
        self.assertTrue(entered.wait(2))

        def callback(_done):
            raise KeyboardInterrupt()

        future.add_done_callback(callback)
        escaped = []
        with patch('threading.excepthook', escaped.append):
            release.set()
            self.h.finish(future)
        self.expected_cleanup_error = self.error('Unavailable', self.h.owner.close)
        self.assertEqual(self.h.owner.snapshot().phase, 'unavailable')
        self.assertEqual(self.h.io.closes, 0)
        self.assertEqual(escaped, [])

    def test_cleanup_failure_is_sticky_no_retry_and_error_text_is_fixed(self):
        self.h.io.close_error = OSError(errno.EIO, 'PRIVATE /private/path')
        self.expected_cleanup_error = self.error('Unavailable', self.h.owner.close)
        self.assertNotIn('PRIVATE', str(self.expected_cleanup_error))
        self.assertEqual(self.h.io.closes, 1)
        self.h.io.close_error = None
        self.assertIs(self.error('Unavailable', self.h.owner.close), self.expected_cleanup_error)
        self.assertEqual(self.h.io.closes, 1)

    def test_join_failure_is_sticky_even_when_later_join_is_possible(self):
        self.h.refresh()
        with patch.object(self.h.owner._worker, 'join', side_effect=KeyboardInterrupt()):
            self.expected_cleanup_error = self.error('Unavailable', self.h.owner.close)
        self.assertIs(self.error('Unavailable', self.h.owner.close), self.expected_cleanup_error)
        self.assertEqual(self.h.io.closes, 0)

    def test_concurrent_close_runs_query_free_cleanup_once(self):
        self.h.refresh()
        errors = []

        def close():
            try:
                self.h.owner.close()
            except BaseException as error:
                errors.append(error)

        workers = [THREAD(target=close) for _ in range(3)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.h.io.closes, 1)
