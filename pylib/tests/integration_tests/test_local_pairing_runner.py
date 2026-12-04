# SPDX-License-Identifier: GPL-2.0-or-later

"""Real GLib and OS signals around the pairing-only producer; no live USB."""

import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import dbus.service

from openrazer.client.dock_pairing import DockPairingClient


class LocalPairingRunnerBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; no desktop bus')
        self.bus = dbus.SessionBus(private=True)
        self.addCleanup(self.bus.close)
        self.assertFalse(self.bus.name_has_owner('org.razer'))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='native-pairing-runner-')))
        self.config = self.root / 'pairing.conf'
        self.config.write_text('[Startup]\nrestore_persistence=false\n')
        self.config.chmod(0o600)

    def spawn(self, mode='idle', *, address=None):
        env = dict(os.environ)
        if address is not None:
            env['DBUS_SESSION_BUS_ADDRESS'] = address
        self.child = self.enterContext(subprocess.Popen(
            [sys.executable, '-m', 'daemon.tests.local_pairing_child', str(self.root), mode],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, start_new_session=True, env=env))
        self.addCleanup(self.dispose)
        owner = self.event('controller')['owner']
        self.control = dbus.Interface(self.bus.get_object(owner, '/test/pairing_runner', introspect=False), 'test.pairing_runner')

    def dispose(self):
        if self.child.poll() is None:
            self.child.kill()  # Only the owned synthetic child, never a host process.
            self.child.wait(5)

    def event(self, expected):
        readable, _, _ = select.select([self.child.stdout], [], [], 8)
        self.assertTrue(readable, f'Missing child event: {expected}')
        line = self.child.stdout.readline()
        self.assertTrue(line, f'Child exited before {expected}')
        value = json.loads(line)
        self.assertEqual(value['event'], expected, value)
        return value

    def until(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = json.loads(str(self.control.report(timeout=2)))
            if predicate(state):
                return state
            time.sleep(.01)
        self.fail('Synthetic runner state did not arrive')

    def ready(self):
        event = self.event('ready')
        self.assertEqual(self.bus.get_name_owner('org.razer'), event['owner'])
        self.assertEqual(event['serial'], 'DOCK123')
        root = dbus.Interface(self.bus.get_object(event['owner'], '/org/razer', introspect=False), 'razer.devices')
        self.assertEqual(list(root.getDevices(timeout=2)), ['DOCK123'])
        self.assertEqual(self.until(lambda value: value['signals'])['reads'], [])
        return event['owner']

    def finish(self, result=0, *, broker_alive=True):
        event = self.event('finished')
        self.assertEqual(event['result'], result)
        self.assertEqual(self.child.wait(5), result)
        self.assertEqual(self.child.stderr.read(), b'')
        report = event['report']
        self.assertFalse(report['connected'])
        self.assertFalse(report['signals'])
        self.assertEqual(report['cleanup_io'], 0)
        if broker_alive:
            self.assertFalse(self.bus.name_has_owner('org.razer'))
        return report

    def test_ready_handoff_serves_passive_state_and_sigint_joins_without_queries(self):
        self.spawn()
        owner = self.ready()
        client = DockPairingClient(self.bus.get_object(owner, '/org/razer/device/DOCK123', introspect=False), 'DOCK123', timeout=2)
        self.assertEqual(client.negotiate()['phase'], 'uninitialized')
        self.child.send_signal(signal.SIGINT)
        report = self.finish()
        self.assertEqual((report['reads'], report['writes']), ([], []))

    def test_startup_stop_has_no_handoff_and_keeps_singleton_until_join(self):
        self.spawn('startup-block')
        self.event('startup-blocked')
        self.child.send_signal(signal.SIGTERM)
        self.assertTrue(self.until(lambda value: value['retired'])['signals'])
        self.assertTrue(self.bus.name_has_owner('org.razer'))
        self.control.releaseWork(timeout=2)
        report = self.finish()
        self.assertTrue(report['closed'])
        self.assertEqual((report['reads'], report['writes']), ([], []))

    def test_stop_joins_entered_scan_and_repeated_signals_do_not_release_ownership(self):
        self.spawn('scan-block')
        owner = self.ready()
        errors = []

        def run_scan():
            bus = dbus.SessionBus(private=True)
            try:
                client = DockPairingClient(bus.get_object(owner, '/org/razer/device/DOCK123', introspect=False), 'DOCK123', timeout=3)
                client.negotiate()
                client.refresh(0)
                # The committed refresh reply may precede its admission drain.
                deadline = time.monotonic() + 2
                while client.state()['busy'] and time.monotonic() < deadline:
                    time.sleep(.01)
                client.scan(1, True)
            except dbus.DBusException as error:
                errors.append(error.get_dbus_name())
            finally:
                bus.close()

        thread = threading.Thread(target=run_scan)
        thread.start()
        try:
            self.event('scan-blocked')
            self.child.send_signal(signal.SIGTERM)
            self.assertTrue(self.until(lambda value: value['retired'])['signals'])
            self.child.send_signal(signal.SIGHUP)
            self.child.send_signal(signal.SIGINT)
            self.assertTrue(self.until(lambda value: value['signals'])['connected'])
            self.assertTrue(self.bus.name_has_owner('org.razer'))
        finally:
            self.control.releaseWork(timeout=2)
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.finish()['writes'], ['pairing_scan'])

    def test_topology_loss_retires_and_joins_without_automatic_reconnect(self):
        self.spawn()
        self.ready()
        self.control.physicalEvent(timeout=2)
        report = self.finish()
        self.assertTrue(report['closed'])
        self.assertEqual((report['reads'], report['writes']), ([], []))

    def test_owned_private_broker_loss_enters_joined_cleanup(self):
        # A second self-owned broker has no includes or service directories.
        config = self.root / 'broker.conf'
        config.write_text('<busconfig><type>session</type><listen>unix:tmpdir=' + str(self.root)
                          + '</listen><auth>EXTERNAL</auth><policy context="default"><allow own="*"/>'
                          + '<allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>')
        broker = self.enterContext(subprocess.Popen(
            ['dbus-daemon', '--nofork', '--print-address=1', '--config-file=' + str(config)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE))

        def stop_broker():
            if broker.poll() is None:
                broker.terminate()
                broker.wait(5)

        self.addCleanup(stop_broker)
        self.assertTrue(select.select([broker.stdout], [], [], 5)[0])
        address = broker.stdout.readline().decode().strip()
        self.bus = dbus.bus.BusConnection(address)
        self.addCleanup(self.bus.close)
        self.spawn(address=address)
        self.ready()
        stop_broker()
        report = self.finish(broker_alive=False)
        self.assertTrue(report['closed'])
        self.assertEqual((report['reads'], report['writes']), ([], []))

    def test_cleanup_failure_keeps_dispatcher_name_and_signals(self):
        self.spawn('cleanup-fail')
        self.ready()
        self.child.send_signal(signal.SIGTERM)
        self.event('cleanup-failed')
        self.child.send_signal(signal.SIGINT)
        state = self.until(lambda value: value['quarantined'])
        self.assertTrue(state['signals'])
        self.assertTrue(state['connected'])
        self.assertTrue(self.bus.name_has_owner('org.razer'))
        self.assertEqual((state['cleanup_io'], state['writes']), (0, []))
        self.assertIsNone(self.child.poll())

    def test_invalid_configuration_joins_without_handoff(self):
        self.config.write_text('[Startup]\nrestore_persistence=true\n')
        self.spawn()
        report = self.finish(1)
        self.assertEqual((report['reads'], report['writes']), ([], []))

    def test_incumbent_remains_sole_owner_without_queueing(self):
        name = dbus.service.BusName('org.razer', bus=self.bus, do_not_queue=True)
        self.spawn()
        self.assertEqual(self.event('finished')['result'], 1)
        self.assertEqual(self.child.wait(5), 1)
        self.assertEqual(self.bus.get_name_owner('org.razer'), self.bus.get_unique_name())
        broker = dbus.Interface(self.bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus'), 'org.freedesktop.DBus')
        self.assertEqual(list(broker.ListQueuedOwners('org.razer')), [self.bus.get_unique_name()])
        self.assertIsNotNone(name)
