# SPDX-License-Identifier: GPL-2.0-or-later

import multiprocessing
import os
import threading
import unittest

import dbus

from openrazer.client.dock_pairing import DockPairingClient
from pylib.tests.integration_tests.dock_pairing_fixture import run_pairing_fixture


class DockPairingBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; no desktop service activation')
        self.process = None
        self.buses, self.pipes = [], []
        self.addCleanup(self.close_clients)
        self.addCleanup(self.stop_fixture)
        self.start_fixture()

    def start_fixture(self):
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        context = multiprocessing.get_context('spawn')
        self.ready, child = context.Pipe(duplex=False)
        self.pipes.append(self.ready)
        self.process = context.Process(target=run_pairing_fixture, args=(child,))
        self.process.start()
        child.close()
        self.assertTrue(self.ready.poll(10))
        message = self.ready.recv()
        self.assertIsInstance(message, dict, message)
        self.owner = message['owner']
        self.bus = dbus.SessionBus(private=True)
        self.buses.append(self.bus)
        self.controller = dbus.Interface(self.bus.get_object(self.owner, '/test/pairing', introspect=False), 'test.pairing')
        proxy = self.bus.get_object(self.owner, '/org/razer/device/DOCK123', introspect=False)
        self.client = DockPairingClient(proxy, 'DOCK123', timeout=2)

    def close_clients(self):
        for bus in self.buses:
            bus.close()
        for pipe in self.pipes:
            pipe.close()

    def stop_fixture(self):
        if self.process is None:
            return
        if self.process.is_alive():
            try:
                self.controller.quit(timeout=2)
            except dbus.DBusException:
                pass  # A topology-triggered shutdown may already have retired the name.
            self.process.join(10)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(3)
            self.fail('Native pairing fixture required forced termination')
        self.assertEqual(self.process.exitcode, 0)
        self.process.close()
        self.process = None

    def results(self):
        self.client.negotiate()
        self.client.refresh(0)
        self.controller.settle()
        state = self.client.scan(1, True)
        self.controller.settle()
        self.assertEqual(state['candidates'], (0xe8,))

    def test_actual_native_introspection_client_and_source_composition_pair_once(self):
        initial = self.client.negotiate()
        self.assertEqual(initial['phase'], 'uninitialized')
        self.assertEqual(list(self.controller.callsMade()), [])
        self.client.refresh(0)
        self.controller.settle()
        self.client.scan(1, True)
        self.controller.settle()
        result = self.client.pair(2, 0xe8, True)
        self.assertEqual((result['phase'], result['serial'], result['identity_generation']), ('verified', 'NAGA123', 31))
        self.controller.settle()
        calls = list(self.controller.callsMade())
        self.assertEqual(calls.count('write:pairing_scan'), 1)
        self.assertEqual(calls.count('write:pairing_select'), 1)
        self.assertEqual(self.client.state()['phase'], 'verified')
        self.assertEqual(list(self.controller.callsMade()), calls)
        root = dbus.Interface(self.bus.get_object(self.owner, '/org/razer', introspect=False), 'razer.devices')
        self.assertEqual(list(root.getDevices()), ['DOCK123'])  # Never a settings/remapping child.

    def test_pairing_worker_does_not_block_glib_and_cancel_cannot_claim_firmware_abort(self):
        self.results()
        self.controller.holdWrite()
        errors = []

        def pair():
            bus = dbus.SessionBus(private=True)
            try:
                client = DockPairingClient(bus.get_object(self.owner, '/org/razer/device/DOCK123', introspect=False), 'DOCK123', timeout=5)
                client.negotiate()
                client.pair(2, 0xe8, True)
            except dbus.DBusException as error:
                errors.append(error.get_dbus_name())
            finally:
                bus.close()

        worker = threading.Thread(target=pair)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'pairing-write-held')
            self.assertTrue(self.controller.ping(timeout=1))
            active = self.client.state()
            self.assertEqual((active['operation'], active['busy']), (3, True))
            cancelled = self.client.cancel(3)
            self.assertEqual((cancelled['phase'], cancelled['busy']), ('uncertain', True))
        finally:
            self.controller.releaseWrite()
            worker.join(6)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ['org.razer.Error.Uncertain'])
        self.controller.settle()
        self.assertEqual(self.client.state()['serial'], '')
        recovered = self.client.reconcile(3)
        self.assertEqual((recovered['phase'], recovered['serial']), ('verified', 'NAGA123'))
        self.assertEqual(list(self.controller.callsMade()).count('write:pairing_select'), 1)

    def test_lost_ack_remains_uncertain_with_no_automatic_queries_or_scan_retry(self):
        self.client.negotiate()
        self.client.refresh(0)
        self.controller.settle()
        self.controller.loseNextAck()
        with self.assertRaises(dbus.DBusException) as raised:
            self.client.scan(1, True)
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.Uncertain')
        self.controller.settle()
        calls = list(self.controller.callsMade())
        self.assertEqual(calls, ['read:pairing_state', 'write:pairing_scan'])
        self.assertEqual(self.client.state()['phase'], 'uncertain')
        self.assertEqual(list(self.controller.callsMade()), calls)
        recovered = self.client.reconcile(2)
        self.assertEqual(recovered['phase'], 'idle')
        self.assertEqual(list(self.controller.callsMade()).count('write:pairing_scan'), 1)

    def test_direct_transport_metadata_blocks_pair_before_dispatch(self):
        self.results()
        self.controller.attachWiredMetadata()
        with self.assertRaises(dbus.DBusException) as raised:
            self.client.pair(2, 0xe8, True)
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.Conflict')
        self.assertNotIn('write:pairing_select', self.controller.callsMade())
        self.assertEqual(self.client.state()['phase'], 'uncertain')

    def test_topology_event_stops_cohort_without_automatic_reconnect(self):
        self.client.negotiate()
        self.controller.physicalEvent(timeout=2)
        self.process.join(6)
        self.assertFalse(self.process.is_alive())
        self.assertEqual(self.process.exitcode, 0)
        self.assertFalse(self.bus.name_has_owner('org.razer'))
        with self.assertRaises(dbus.DBusException):
            self.client.state()

    def test_old_native_handle_cannot_follow_replacement_owner_with_same_registration_numbers(self):
        first = self.client.negotiate()
        old, previous_owner = self.client, self.owner
        self.stop_fixture()
        self.start_fixture()
        second = self.client.negotiate()
        self.assertNotEqual(previous_owner, self.owner)
        self.assertEqual(first['generation'], second['generation'])
        with self.assertRaises(dbus.DBusException):
            old.state()
