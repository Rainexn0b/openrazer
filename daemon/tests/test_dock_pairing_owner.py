# SPDX-License-Identifier: GPL-2.0-or-later

"""Async owner against the actual pinned transport with scripted fake I/O."""

from dataclasses import replace
import threading
import unittest

from daemon.tests.dock_pairing_fakes import Harness, IDLE, RESULTS, VERIFIED, barrier
from openrazer_daemon.misc.dock_pairing_types import PairingError


class DockPairingOwnerTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self)
        self.addCleanup(self.h.owner.close)
        self.addCleanup(lambda: self.assertEqual(list(self.h.io.script), []))

    def error(self, code, function, *args):
        with self.assertRaises(PairingError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)

    def test_construction_and_snapshot_are_passive(self):
        state = self.h.owner.snapshot()
        self.assertEqual((state.operation, state.phase, state.busy), (0, 'uninitialized', False))
        self.assertEqual(self.h.io.calls, [])
        self.assertEqual(self.h.topology_calls, 0)
        with self.assertRaises(AttributeError):
            state.phase = 'verified'

    def test_explicit_refresh_scan_pair_and_verified_identity(self):
        result = self.h.results()
        self.assertEqual((result.operation, result.phase, result.candidates), (2, 'results', (0xe8,)))
        self.assertFalse(self.h.owner.snapshot().busy)
        self.h.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
        self.h.io.step('read', 'pairing_state', VERIFIED)
        result = self.h.finish(self.h.request('pair', 0xe8, True))
        self.assertEqual((result.operation, result.phase, result.identity_generation, result.serial), (3, 'verified', 31, 'NAGA123'))
        self.assertNotIn('NAGA123', repr(result))
        self.assertEqual(self.h.topology_calls, 4)

    def test_invalid_ack_pid_tokens_and_uninitialized_requests_never_admit(self):
        for name, args in (('scan', (False,)), ('scan', (1,)), ('pair', (0xe8, False)), ('pair', (True, True)), ('pair', (0xab, True))):
            self.error('InvalidArgument', self.h.request, name, *args)
        for generation, operation in ((True, 0), (1, False), (0, 0), (1, -1), ('1', 0)):
            self.error('InvalidArgument', self.h.owner.refresh, generation, operation)
        self.error('StaleRegistration', self.h.owner.refresh, self.h.parent.generation + 1, 0)
        self.error('NotReady', self.h.request, 'scan', True)
        self.error('NotReady', self.h.request, 'reconcile')
        self.assertEqual(self.h.owner.snapshot().operation, 0)
        self.assertEqual(self.h.io.calls, [])

    def test_stale_operation_and_exhaustion_never_wrap_or_start(self):
        self.h.refresh()
        self.error('StaleRegistration', self.h.owner.refresh, self.h.parent.generation, 0)
        self.h.owner._snapshot = replace(self.h.owner.snapshot(), operation=(1 << 64) - 2)
        self.error('Unavailable', self.h.request, 'refresh')
        self.assertEqual(len(self.h.io.calls), 1)

    def test_multiple_duplicate_or_foreign_candidates_never_select(self):
        for text in (b'1:17:24:2:0:0:-\n', b'1:17:24:2:2:00e8:00e8:0:-\n', b'1:17:24:2:1:00ab:0:-\n'):
            h = Harness(self)
            try:
                h.refresh()
                h.scan_script(text)
                h.finish(h.request('scan', True))
                self.error('NotReady', h.request, 'pair', 0xe8, True)
                self.assertEqual(len(h.io.calls), 3)
            finally:
                h.owner.close()

    def test_topology_must_explicitly_allow_before_any_mutation(self):
        for value in (False, None, 1):
            h = Harness(self)
            try:
                h.refresh()
                h.topology = lambda: value
                self.error('Conflict', h.finish, h.request('scan', True))
                self.assertEqual(len(h.io.calls), 1)
                # Passive refresh cannot reopen a locally uncertain admission.
                h.refresh()
                self.assertEqual(h.owner.snapshot().phase, 'uncertain')
                self.error('NotReady', h.request, 'scan', True)
            finally:
                h.owner.close()

    def test_refresh_cannot_adopt_results_or_clear_cancelled_selection(self):
        self.h.results()
        self.h.request('cancel')
        self.h.refresh(RESULTS)
        state = self.h.owner.snapshot()
        self.assertEqual((state.phase, state.candidates, state.serial), ('uncertain', (), ''))
        self.error('NotReady', self.h.request, 'pair', 0xe8, True)

    def test_cancel_idle_requires_explicit_reconciliation_not_refresh(self):
        self.h.refresh()
        self.h.request('cancel')
        self.h.refresh(IDLE)
        self.assertEqual(self.h.owner.snapshot().phase, 'uncertain')
        self.error('NotReady', self.h.request, 'scan', True)
        self.h.io.step('read', 'pairing_state', IDLE)
        self.h.io.step('write', 'pairing_reconcile', b'1:17:23\n')
        self.h.io.step('read', 'pairing_state', b'1:17:24:0:0:0:-\n')
        self.assertEqual(self.h.finish(self.h.request('reconcile')).phase, 'idle')

    def test_cancel_during_pair_retains_worker_but_never_publishes_late_success(self):
        self.h.results()
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.io.step('write', 'pairing_select', hold)
        self.h.io.step('read', 'pairing_state', VERIFIED)
        future = self.h.request('pair', 0xe8, True)
        self.assertTrue(entered.wait(2))
        self.h.request('cancel')
        self.assertTrue(self.h.owner.snapshot().busy)
        self.error('Busy', self.h.request, 'refresh')
        release.set()
        self.error('Uncertain', self.h.finish, future)
        self.assertEqual(self.h.owner.snapshot().phase, 'uncertain')
        self.h.refresh(VERIFIED)
        self.assertEqual((self.h.owner.snapshot().phase, self.h.owner.snapshot().serial), ('uncertain', ''))
        self.h.io.step('read', 'pairing_state', VERIFIED)
        self.h.io.step('write', 'pairing_reconcile', b'1:17:24\n')
        self.h.io.step('read', 'pairing_state', VERIFIED)
        self.assertEqual(self.h.finish(self.h.request('reconcile')).phase, 'verified')

    def test_callbacks_keep_admission_and_parent_lifetime_without_owner_lock(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.io.step('read', 'pairing_state', lambda _: (hold(), IDLE)[1])
        future = self.h.request('refresh')
        self.assertTrue(entered.wait(2))
        called, callback_release, callback_hold = barrier()
        self.addCleanup(callback_release.set)
        seen = []

        def callback(done):
            self.h.unlocked()
            seen.append((self.h.active, self.h.owner.snapshot().busy, done.result().phase))
            self.error('Busy', self.h.request, 'refresh')
            callback_hold()

        future.add_done_callback(callback)
        release.set()
        self.assertTrue(called.wait(2))
        self.assertEqual(seen, [(1, True, 'idle')])
        self.assertEqual(self.h.io.closes, 0)
        callback_release.set()
        self.h.finish(future)
        self.assertFalse(self.h.owner.snapshot().busy)
        self.assertEqual(self.h.active, 0)

    def test_retirement_during_read_never_adopts_replacement(self):
        def replace_parent(_):
            with self.h.collection_lock:
                del self.h.collection[self.h.parent.route.device_id]
            return IDLE

        self.h.io.step('read', 'pairing_state', replace_parent)
        self.error('StaleRegistration', self.h.finish, self.h.request('refresh'))
        self.assertEqual(self.h.owner.snapshot().phase, 'uncertain')

    def test_owner_close_is_query_free_and_waits_for_entered_io(self):
        self.h.refresh()
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.h.io.step('write', 'pairing_scan', hold)
        future = self.h.request('scan', True)
        self.assertTrue(entered.wait(2))
        retired, closed = threading.Event(), threading.Event()

        def close():
            self.h.owner.retire()
            retired.set()
            self.h.owner.close()
            closed.set()

        closer = threading.Thread(target=close)
        closer.start()
        self.assertTrue(retired.wait(2))
        self.assertFalse(closed.is_set())
        self.assertEqual(self.h.io.closes, 0)
        release.set()
        closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(self.h.io.closes, 1)
        self.error('Uncertain', self.h.finish, future)
        self.assertEqual(self.h.owner.snapshot().phase, 'unavailable')
