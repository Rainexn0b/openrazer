# SPDX-License-Identifier: GPL-2.0-or-later

"""Opted-in real daemon on an activation-free bus; test-owned driver files only."""

import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import traceback
from types import SimpleNamespace
import unittest

import dbus
import dbus.service

from openrazer._fake_driver import FakeDevice
from openrazer.client.devices.mice import RazerMouse
from pylib.tests.integration_tests._fake_daemon import IsolatedDaemon


class CandidateDaemon(IsolatedDaemon):
    def instrument(self, ready, fake):
        self.fixture_ready, self.fixture_fake = ready, fake
        self.fixture_release = threading.Event()
        self.fixture_release.set()
        self.fixture_hold = self.fixture_notice = False
        self.fixture_counts = [0, 0]
        self.fixture_device = SimpleNamespace(sys_name=Path(fake._tmp_dir).name, sys_path=fake._tmp_dir)
        self.instrument_service()

    def instrument_service(self):
        self.fixture_service = self._razer_devices['NAGA123'].dbus
        service = self.fixture_service
        original_path = service.get_driver_path
        original_retire = service.receiver_operations.retire

        def path(name):
            if name == 'dpi' and self.fixture_hold:
                self.fixture_hold = False
                self.fixture_ready.send('dpi-held')
                if not self.fixture_release.wait(5):
                    raise RuntimeError('Missing fake DPI release')
            return original_path(name)

        def retire():
            original_retire()
            if self.fixture_notice:
                self.fixture_notice = False
                self.fixture_ready.send('retired')
        service.get_driver_path = path
        service.receiver_operations.retire = retire

    def device_added(self):
        self.fixture_counts[0] += 1
        super().device_added()

    def device_removed(self):
        self.fixture_counts[1] += 1
        super().device_removed()

    @dbus.service.method('test.fixture', out_signature='b')
    def ping(self):
        return True

    @dbus.service.method('test.fixture', out_signature='ai')
    def counts(self):
        return self.fixture_counts

    @dbus.service.method('test.fixture')
    def holdNextDPI(self):
        self.fixture_release.clear()
        self.fixture_hold = True

    @dbus.service.method('test.fixture')
    def releaseWorker(self):
        self.fixture_release.set()

    def complete_fixture(self, future, reply, failure, instrument=False):
        def done(completed):
            try:
                completed.result()
                error = None
            except Exception as caught:
                error = str(caught)

            def deliver():
                if error is None:
                    if instrument:
                        self.instrument_service()
                    reply()
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            from gi.repository import GLib
            GLib.idle_add(deliver)
        future.add_done_callback(done)

    @dbus.service.method('test.fixture', async_callbacks=('reply', 'failure'))
    def removeCandidate(self, reply, failure):
        self.fixture_notice = True
        self.complete_fixture(self._remove_device(self.fixture_device), reply, failure)

    @dbus.service.method('test.fixture', async_callbacks=('reply', 'failure'))
    def addCandidate(self, reply, failure):
        self.complete_fixture(self._add_device(self.fixture_device), reply, failure, instrument=True)


def run_daemon(ready):
    daemon = None
    with tempfile.TemporaryDirectory(prefix='candidate-daemon-') as temporary:
        root = Path(temporary)
        fake = FakeDevice('razernagav3prowireless', serial='NAGA123\n', tmp_dir=str(root / 'driver'))
        fake.set('device_last_activity', '-1')
        config = root / 'razer.conf'
        config.write_text('[Startup]\nrestore_persistence = false\nbattery_notifier = false\nsync_effects_enabled = false\ndevices_off_on_screensaver = false\n')
        try:
            daemon = CandidateDaemon(test_dir=str(root / 'driver'), config_file=str(config),
                                     log_dir=str(root / 'logs'), _candidate_receivers=True)
            with daemon._device_lock:
                pending = [entry.active for entry in daemon._candidate_receiver_lifecycle._entries.values() if entry.active is not None]
            for future in pending:
                future.result(5)
            daemon.instrument(ready, fake)
            ready.send(None)
            daemon.run()
        except BaseException:
            ready.send(traceback.format_exc())
            raise
        finally:
            if daemon is not None:
                if hasattr(daemon, 'fixture_release'):
                    daemon.fixture_release.set()
                    daemon.fixture_notice = False
                daemon.quit(None)
                if daemon._lifecycle.workers or daemon._lifecycle.claims or daemon._lifecycle.quarantined:
                    raise RuntimeError('Candidate daemon leaked worker/claim/resource ownership')
            fake.close()
            ready.close()


class ReceiverLifecycleBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; never use the desktop bus')
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        context = multiprocessing.get_context('spawn')
        self.ready, child = context.Pipe(duplex=False)
        self.addCleanup(self.ready.close)
        self.process = context.Process(target=run_daemon, args=(child,))
        try:
            self.process.start()
        except BaseException:
            self.process.close()
            raise
        finally:
            child.close()
        self.addCleanup(self.stop_daemon)
        self.assertTrue(self.ready.poll(10))
        self.assertIsNone(self.ready.recv())
        proxy = dbus.SessionBus().get_object('org.razer', '/org/razer')
        self.controller = dbus.Interface(proxy, 'test.fixture')
        self.devices = dbus.Interface(proxy, 'razer.devices')

    def stop_daemon(self):
        process = self.process
        try:
            if process.is_alive():
                proxy = dbus.SessionBus().get_object('org.razer', '/org/razer')
                dbus.Interface(proxy, 'test.fixture').releaseWorker()
                dbus.Interface(proxy, 'razer.daemon').stop(timeout=5)
                process.join(5)
        finally:
            if process.is_alive():
                process.terminate()
                process.join(5)
            exitcode = process.exitcode
            process.close()
        self.assertEqual(exitcode, 0)

    def test_actual_opted_daemon_registers_removes_and_readds_without_legacy_path(self):
        self.assertEqual(list(self.devices.getDevices()), ['NAGA123'])
        mouse = RazerMouse('NAGA123')
        self.assertEqual(mouse.dpi, (800, 800))
        mouse.dpi = (1600, 3200)
        self.assertEqual(mouse.dpi, (1600, 3200))
        self.assertEqual(list(self.controller.counts()), [0, 0])
        self.controller.removeCandidate()
        self.assertEqual(list(self.devices.getDevices()), [])
        self.controller.addCandidate()
        replacement = RazerMouse('NAGA123')
        self.assertEqual(replacement.dpi, (1600, 3200))
        self.assertFalse(replacement.has('transport_info'))
        self.assertEqual(list(self.controller.counts()), [1, 1])

    def test_actual_opted_removal_fences_blocked_rpc_without_blocking_glib(self):
        self.controller.holdNextDPI()
        read_errors, remove_errors = [], []

        def read():
            bus = dbus.SessionBus(private=True)
            try:
                proxy = bus.get_object('org.razer', '/org/razer/device/NAGA123')
                dbus.Interface(proxy, 'razer.device.dpi').getDPI()
            except dbus.DBusException as error:
                read_errors.append(error.get_dbus_name())
            finally:
                bus.close()

        def remove():
            bus = dbus.SessionBus(private=True)
            try:
                proxy = bus.get_object('org.razer', '/org/razer')
                dbus.Interface(proxy, 'test.fixture').removeCandidate()
            except BaseException as error:
                remove_errors.append(error)
            finally:
                bus.close()
        reader, remover = threading.Thread(target=read), threading.Thread(target=remove)
        reader.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'dpi-held')
            remover.start()
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'retired')
            self.assertTrue(self.controller.ping(timeout=2))
            self.assertEqual(list(self.devices.getDevices()), [])
            self.assertTrue(remover.is_alive())
        finally:
            self.controller.releaseWorker()
            reader.join(5)
            if remover.ident is not None:
                remover.join(5)
        self.assertFalse(reader.is_alive())
        self.assertFalse(remover.is_alive())
        self.assertEqual(read_errors, ['org.razer.Error.NotReady'])
        self.assertEqual(remove_errors, [])
