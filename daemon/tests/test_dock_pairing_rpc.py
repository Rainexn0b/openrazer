# SPDX-License-Identifier: GPL-2.0-or-later

import os
import tempfile
import threading
import unittest
from unittest.mock import patch

import dbus

from daemon.tests.dock_pairing_fakes import IDLE, RESULTS, VERIFIED, barrier
from daemon.tests.dock_pairing_registration_fakes import RegisteredDock
from openrazer.client.dock_pairing_state import parse_capabilities, parse_pairing_state
from openrazer_daemon.misc.dock_pairing_types import PairingError


class PairingRPCTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pairing-rpc-')
        self.addCleanup(temporary.cleanup)
        self.dock = RegisteredDock(self, temporary.name)
        self.dock.execute()
        self.registration = self.dock.registration
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.assertTrue(self.registration.close())
        self.assertEqual(self.dock.state.claims, {})
        self.assertEqual(self.dock.state.quarantined, {})
        self.assertEqual(self.dock.publication.exports, {})
        self.assertEqual(list(self.dock.io.script), [])

    def assert_code(self, value, code):
        self.assertIsInstance(value, dbus.DBusException)
        self.assertEqual(value.get_dbus_name(), 'org.razer.Error.' + code)
        self.assertEqual(str(value).split(': ')[-1], code)

    def test_capabilities_metadata_and_initial_snapshot_are_passive_and_strict(self):
        parse_capabilities(self.dock.rpc('getPairingCapabilities'))
        state = parse_pairing_state(self.dock.rpc('getPairingState'), 'DOCK123')
        self.assertEqual((state['phase'], state['operation'], state['busy']), ('uninitialized', 0, False))
        self.assertEqual(self.dock.rpc('getSerial'), 'DOCK123')
        self.assertEqual(self.dock.rpc('getVidPid'), [0x1532, 0xa4])
        self.assertEqual(self.dock.io.calls, [])

    def test_generation_bound_explicit_refresh_scan_and_pair(self):
        self.dock.io.step('read', 'pairing_state', IDLE)
        state = self.dock.rpc('refreshPairing', *self.dock.args())
        self.assertEqual(state['phase'], 'idle')
        self.dock.io.step('write', 'pairing_scan', b'1:17:23\n')
        self.dock.io.step('read', 'pairing_state', RESULTS)
        state = self.dock.rpc('scanNearby', *self.dock.args(), True)
        self.assertEqual(tuple(state['candidates']), (0xe8,))
        self.dock.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
        self.dock.io.step('read', 'pairing_state', VERIFIED)
        state = parse_pairing_state(self.dock.rpc('pairNearby', *self.dock.args(), 0xe8, True), 'DOCK123')
        self.assertEqual((state['phase'], state['serial'], state['identity_generation']), ('verified', 'NAGA123', 31))

    def test_invalid_arguments_and_stale_operation_do_not_admit_or_query(self):
        for generation, operation in ((True, 0), (1, False), ('1', 0), (0, 0), (1, -1), (dbus.Int64(1), 0)):
            self.assert_code(self.dock.rpc('refreshPairing', generation, operation), 'InvalidArgument')
        for ack in (False, 1, 'true'):
            self.assert_code(self.dock.rpc('scanNearby', *self.dock.args(), ack), 'InvalidArgument')
        for pid, ack in ((True, True), (0xab, True), (0xe8, 1), (0xe8, False)):
            self.assert_code(self.dock.rpc('pairNearby', *self.dock.args(), pid, ack), 'InvalidArgument')
        self.assert_code(self.dock.rpc('refreshPairing', 999, 0), 'StaleRegistration')
        self.assert_code(self.dock.rpc('refreshPairing', self.registration.identity.generation, 1), 'StaleRegistration')
        self.assertEqual(self.registration.owner.snapshot().operation, 0)
        self.assertEqual(self.dock.io.calls, [])

    def test_unknown_backend_errors_are_fixed_not_exception_messages(self):
        self.dock.io.step('read', 'pairing_state', RuntimeError('PRIVATE_SERIAL /private/path'))
        self.assert_code(self.dock.rpc('refreshPairing', *self.dock.args()), 'Unavailable')

    def test_queued_replies_retire_without_glib_or_native_callback_after_close(self):
        replies, failures = [], []
        self.dock.service.getPairingState(reply=replies.append, failure=failures.append)
        emit = self.dock.callbacks.get(timeout=2)
        self.assertEqual(len(self.dock.service.replies._calls), 1)
        self.registration.close()
        self.assertFalse(emit())
        self.assertEqual((replies, failures), ([], []))
        self.assertEqual(self.dock.service.replies._calls, set())

    def test_queued_reply_budget_is_bounded_including_passive_requests(self):
        callbacks = []
        for _ in range(16):
            self.dock.service.getPairingState(reply=lambda _: None, failure=lambda _: None)
            callbacks.append(self.dock.callbacks.get(timeout=2))
        failures = []
        self.dock.service.getPairingState(reply=lambda _: self.fail('Over-budget reply'), failure=failures.append)
        self.assertEqual(len(failures), 1)
        self.assert_code(failures[0], 'Busy')
        self.assertEqual(len(self.dock.service.replies._calls), 16)
        for callback in callbacks:
            callback()
        self.assertEqual(self.dock.service.replies._calls, set())

    def test_entered_native_reply_retains_export_and_parent_pins_until_return(self):
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.dock.service.getPairingState(reply=hold, failure=lambda _: self.fail('Unexpected failure'))
        emit = self.dock.callbacks.get(timeout=2)
        dispatcher = threading.Thread(target=emit)
        dispatcher.start()
        self.assertTrue(entered.wait(2))
        closed, errors = threading.Event(), []

        def close():
            try:
                self.registration.close()
                closed.set()
            except BaseException as error:
                errors.append(error)

        pins = self.registration._pins
        closer = threading.Thread(target=close)
        closer.start()
        self.assertFalse(closed.wait(0.05))
        for descriptor in pins:
            os.fstat(descriptor)
        self.assertEqual(len(self.dock.publication.exports), 1)
        release.set()
        dispatcher.join(3)
        closer.join(3)
        self.assertFalse(dispatcher.is_alive() or closer.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())

    def test_native_reply_cannot_close_its_own_registration(self):
        observed = []

        def reply(_value):
            with self.assertRaises(RuntimeError):
                self.registration.close()
            observed.append(self.registration.current())

        self.dock.service.getPairingState(reply=reply, failure=lambda _: self.fail('Unexpected failure'))
        self.dock.callbacks.get(timeout=2)()
        self.assertEqual(observed, [True])


class PairingRPCFailureRetentionTest(unittest.TestCase):
    def test_schedule_delivery_and_unpublication_failures_are_sticky_quarantine(self):
        for kind in ('schedule', 'delivery', 'unpublish', 'native-start'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory(prefix='pairing-quarantine-') as temporary:
                dock = RegisteredDock(self, temporary)
                dock.execute()
                registration = dock.registration
                pins = (*registration._pins, registration._io._directory)
                try:
                    if kind == 'schedule':
                        with patch.object(dock.service.replies, 'idle_add', side_effect=RuntimeError('PRIVATE')):
                            dock.service.getPairingState(reply=lambda _: None, failure=lambda _: None)
                    elif kind == 'delivery':
                        dock.service.getPairingState(reply=lambda _: (_ for _ in ()).throw(KeyboardInterrupt()), failure=lambda _: None)
                        dock.callbacks.get(timeout=2)()
                    elif kind == 'native-start':
                        with patch('openrazer_daemon.misc.dock_pairing.threading.Thread.start', side_effect=KeyboardInterrupt()):
                            with self.assertRaises(PairingError):
                                registration.owner.refresh(*dock.args())
                    with patch.object(dock.publication, 'unpublish', side_effect=RuntimeError('PRIVATE')) if kind == 'unpublish' else patch('builtins.open', wraps=open):
                        with self.assertRaises(PairingError) as first:
                            registration.close()
                    with self.assertRaises(PairingError) as second:
                        registration.close()
                    self.assertIs(first.exception, second.exception)
                    self.assertIs(dock.state.quarantined[dock.epoch], registration)
                    self.assertIs(dock.state.claims['DOCK123'], dock.epoch)
                    self.assertEqual(len(dock.publication.exports), 1)
                    for descriptor in registration._pins:
                        os.fstat(descriptor)
                finally:
                    # Test-only disposal after proving the production barrier;
                    # never reset its sticky failure or claim product recovery.
                    for descriptor in pins:
                        try:
                            os.close(descriptor)
                        except OSError:
                            pass
                    dock.publication.exports.clear()
