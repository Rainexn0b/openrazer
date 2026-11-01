# SPDX-License-Identifier: GPL-2.0-or-later

"""Real native runner/name/settings/signals, exclusively owned fake children."""

import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import dbus

from openrazer.client.devices.mice import RazerMouse


class LocalDockRunnerBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; no desktop bus')
        self.bus = dbus.SessionBus()
        self.assertFalse(self.bus.name_has_owner('org.razer'))
        temporary = tempfile.TemporaryDirectory(prefix='local-runner-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        config = self.root / 'local.conf'
        config.write_text('[Startup]\nrestore_persistence=false\n')
        config.chmod(0o600)
        self.child = None
        self.addCleanup(self.dispose)

    def spawn(self, mode='idle', address=None):
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
        if address is not None:
            env['DBUS_SESSION_BUS_ADDRESS'] = address
        self.child = subprocess.Popen([sys.executable, '-m', 'daemon.tests.local_dock_child', str(self.root), mode],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                      env=env, start_new_session=True)
        controller = self.line('controller')
        self.control = dbus.Interface(self.bus.get_object(controller['owner'], '/test/local', introspect=False), 'test.local')

    def line(self, expected):
        self.assertIsNotNone(self.child.stdout)
        readable, _, _ = select.select([self.child.stdout], [], [], 10)
        self.assertTrue(readable, f'Missing owned-child event {expected}')
        line = self.child.stdout.readline()
        if not line:
            self.child.wait(3)
            self.fail(f'Owned child exited ({self.child.returncode}) before event {expected}: {self.child.stderr.read()!r}')
        document = json.loads(line)
        self.assertEqual(document['event'], expected, document)
        return document

    def report(self):
        return json.loads(str(self.control.report(timeout=3)))

    def ready(self):
        self.line('ready')
        self.assertTrue(self.control.settle(timeout=10))
        root = dbus.Interface(self.bus.get_object('org.razer', '/org/razer', introspect=False), 'razer.devices')
        self.assertEqual(sorted(root.getDevices()), ['DOCK123', 'NAGA123'])

    def finish(self, result=0, broker_alive=True):
        document = self.line('finished')
        self.assertEqual(document['result'], result)
        self.child.wait(10)
        self.assertEqual(self.child.returncode, result)
        stderr = self.child.stderr.read()
        self.assertEqual(stderr, b'')
        self.assertEqual(document['report']['cleanup_reads'], 0)
        self.assertFalse(document['report']['native_connected'])
        self.assertFalse(document['report']['signals_owned'])
        self.assertEqual(document['native_busnames'], 0)
        if broker_alive:
            self.assertFalse(self.bus.name_has_owner('org.razer'))
        self.child.stdout.close()
        self.child.stderr.close()
        self.child = None
        return document

    def dispose(self):
        if self.child is not None:
            if self.child.poll() is None:
                # Only a Popen-owned synthetic failed child, never a host process/group.
                self.child.kill()
            self.child.wait(5)
            self.child.stdout.close()
            self.child.stderr.close()

    def test_real_settings_and_sigterm_shutdown_use_one_native_name_owner(self):
        self.spawn()
        self.ready()
        settings = RazerMouse('NAGA123').dock_settings
        self.assertEqual(settings.read('mouse_poll_rate')['observed'], (1000,))
        self.assertEqual(settings.write('mouse_poll_rate', (8000,))['observed'], (8000,))
        self.assertEqual(self.report()['writes'], ['mouse_poll_rate'])
        self.assertTrue(self.report()['signals_owned'])
        self.child.send_signal(signal.SIGTERM)
        self.finish()

    def test_sigint_on_idle_dispatch_is_joined_and_query_free(self):
        self.spawn()
        self.ready()
        self.child.send_signal(signal.SIGINT)
        self.finish()

    def test_native_root_stop_requests_joined_cleanup_not_legacy_quit(self):
        self.spawn()
        self.ready()
        root = dbus.Interface(self.bus.get_object('org.razer', '/org/razer', introspect=False), 'razer.daemon')
        root.stop()
        self.finish()

    def test_signal_during_partial_startup_fences_before_late_monitor_and_inventory(self):
        self.spawn('startup-block')
        self.line('startup-blocked')
        self.child.send_signal(signal.SIGTERM)
        self.wait_report(lambda state: state['stopping'])
        self.assertTrue(self.bus.name_has_owner('org.razer'))
        self.assertTrue(self.report()['signals_owned'])
        self.assertEqual(self.report()['monitor_opened'], 0)
        self.control.releaseWorker()
        document = self.finish()
        self.assertEqual(document['report']['writes'], [])

    def test_repeated_signals_do_not_release_singleton_during_blocked_cleanup(self):
        self.spawn('cleanup-block')
        self.ready()
        self.child.send_signal(signal.SIGTERM)
        self.line('cleanup-blocked')
        self.child.send_signal(signal.SIGINT)
        self.child.send_signal(signal.SIGHUP)
        self.assertTrue(self.report()['signals_owned'])
        self.assertTrue(self.bus.name_has_owner('org.razer'))
        self.assertIsNone(self.child.poll())
        self.control.releaseWorker()
        self.finish()

    def test_failed_cleanup_retains_singleton_and_signal_leases_without_retry(self):
        self.spawn('cleanup-fail')
        self.ready()
        self.child.send_signal(signal.SIGTERM)
        self.line('cleanup-failed')
        self.wait_report(lambda state: state['quarantined'])
        self.child.send_signal(signal.SIGINT)
        state = self.report()
        self.assertTrue(state['signals_owned'])
        self.assertTrue(state['native_connected'])
        self.assertTrue(self.bus.name_has_owner('org.razer'))
        self.assertEqual(state['cleanup_reads'], 0)
        self.assertIsNone(self.child.poll())

    def test_failure_after_parent_work_has_entered_joins_before_releasing_name(self):
        self.spawn('partial-fail')
        document = self.finish(1)
        self.assertTrue(document['report']['closed'])
        self.assertEqual(document['report']['writes'], [])

    def test_invalid_private_configuration_exits_before_monitor_or_device_work(self):
        (self.root / 'local.conf').write_text('[Startup]\nrestore_persistence=true\n')
        self.spawn()
        document = self.finish(1)
        self.assertEqual(document['report']['monitor_opened'], 0)
        self.assertEqual(document['report']['writes'], [])

    def test_malformed_intent_is_not_reset_migrated_or_applied(self):
        path = self.root / 'intent.json'
        path.write_text('{broken user state')
        path.chmod(0o600)
        self.spawn()
        document = self.finish(1)
        self.assertEqual(document['report']['monitor_opened'], 0)
        self.assertEqual(path.read_text(), '{broken user state')

    def test_requested_intent_reloads_pending_without_automatic_restore(self):
        self.spawn()
        self.ready()
        old = RazerMouse('NAGA123').dock_settings
        old.write('mouse_poll_rate', (8000,))
        self.child.send_signal(signal.SIGTERM)
        self.finish()
        self.spawn()
        self.ready()
        current = RazerMouse('NAGA123').dock_settings
        state = current.state('mouse_poll_rate')
        self.assertEqual(state['requested'], (8000,))
        self.assertTrue(state['pending'])
        self.assertTrue(state['requested_persisted'])
        self.assertEqual(self.report()['writes'], [])
        with self.assertRaises(dbus.DBusException):
            old.state('mouse_poll_rate')
        self.assertEqual(current.restore('mouse_poll_rate')['observed'], (8000,))
        self.child.send_signal(signal.SIGTERM)
        self.finish()

    def test_incumbent_is_preserved_and_contender_is_never_queued(self):
        name = dbus.service.BusName('org.razer', bus=self.bus, do_not_queue=True)
        owner = self.bus.get_unique_name()
        self.spawn()
        document = self.line('finished')
        self.assertEqual(document['result'], 1)
        self.child.wait(5)
        self.assertEqual(self.child.returncode, 1)
        self.assertEqual(self.child.stderr.read(), b'')
        self.assertEqual(self.bus.get_name_owner('org.razer'), owner)
        self.assertEqual(document['report']['monitor_opened'], 0)
        broker = dbus.Interface(self.bus.get_object('org.freedesktop.DBus', '/org/freedesktop/DBus'), 'org.freedesktop.DBus')
        self.assertEqual(list(broker.ListQueuedOwners('org.razer')), [owner])
        self.assertIsNotNone(name)

    def test_owned_private_broker_loss_enters_joined_cleanup_not_libdbus_exit(self):
        config = self.root / 'broker.conf'
        config.write_text('<busconfig><type>session</type><listen>unix:tmpdir=' + str(self.root)
                          + '</listen><auth>EXTERNAL</auth><policy context="default"><allow own="*"/>'
                          + '<allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>')
        broker = subprocess.Popen(['dbus-daemon', '--nofork', '--print-address=1', '--config-file=' + str(config)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, start_new_session=True)
        try:
            readable, _, _ = select.select([broker.stdout], [], [], 5)
            self.assertTrue(readable)
            address = broker.stdout.readline().decode().strip()
            nested = dbus.bus.BusConnection(address)
            self.addCleanup(nested.close)
            self.bus = nested
            self.spawn(address=address)
            self.ready()
            broker.terminate()  # Only this Popen-owned, activation-free test broker.
            broker.wait(5)
            self.finish(broker_alive=False)
        finally:
            if broker.poll() is None:
                broker.kill()
            broker.wait(5)
            broker.stdout.close()
            broker.stderr.close()

    def wait_report(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self.report()
            if predicate(state):
                return state
        self.fail('Owned child did not reach the expected lifecycle state')
