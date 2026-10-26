# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual passive watcher/daemon/native snapshots, temporary files/private bus."""

import multiprocessing
import os
import threading
import unittest
from unittest.mock import patch

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse
from pylib.tests.integration_tests import test_dock_discovery as events
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle
from pylib.tests.integration_tests import test_dock_settings_rpc as settings


def frame(sequence=1, values=(800, 1600), generation=1):
    return f'1:1:{generation}:1:00e8:NAGA123:{sequence}:{values[0]}:{values[1]}\n'


class DPIFixture(settings.SettingsFixture):
    def bootstrap(self):
        self.dpi_pending = None
        self.hold_passive = False

        def factory(descriptor, changed):
            self.dpi_watcher = events.PipeNotifications(descriptor, lambda: self.dpi_changed(changed()))
            return self.dpi_watcher
        with patch('openrazer_daemon.misc.dock_discovery.DockNotifications', factory):
            super().bootstrap()
        control = self.manager.children._parents[self.root.name].control
        read = control._io.read

        def instrumented(name):
            if name == 'mouse_dpi_observation' and self.hold_passive:
                self.hold_passive = False
                self.ready.send('dpi-held')
                if not self.release.wait(5):
                    raise RuntimeError('Missing passive DPI release')
            return read(name)
        control._io.read = instrumented

    def dpi_changed(self, future):
        with self.state.lock:
            pending, self.dpi_pending = self.dpi_pending, None
        if pending is None:
            return

        def drain():
            error = None
            try:
                if future is not None:
                    future.result(5)
                for _ in range(20):
                    with self.state.lock:
                        workers = list(self.manager.children._workers)
                    if not workers:
                        break
                    for worker in workers:
                        worker.join(5)
                        if worker.is_alive():
                            raise RuntimeError('Passive DPI completion did not drain')
            except Exception as caught:
                error = str(caught)

            def emit():
                reply, failure = pending
                if error is None:
                    reply(future is not None)
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            self.idle_add(emit)
        worker = threading.Thread(target=drain)
        self.waiters.append(worker)
        worker.start()

    @dbus.service.method('test.fixture', in_signature='s', out_signature='b', async_callbacks=('reply', 'failure'))
    def observeFrame(self, value, reply, failure):
        self.fake.set('mouse_dpi_observation', str(value))
        with self.state.lock:
            self.dpi_pending = reply, failure
        self.dpi_watcher.emit()

    @dbus.service.method('test.fixture')
    def holdPassive(self):
        self.release.clear()
        self.hold_passive = True


def serve_dpi(ready, path):
    os.environ['OPENRAZER_TEST_INTENT_PATH'] = path
    lifecycle.run_fixture(ready, DPIFixture)


class DockDPIBusTest(unittest.TestCase):
    # Reuse startup/owned temporary state without inheriting the old test cases.
    setUp = settings.DockSettingsBusTest.setUp
    stop_fixture = settings.DockSettingsBusTest.stop_fixture
    process: object
    ready: object
    controller: object
    path: str

    def start_fixture(self):
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        context = multiprocessing.get_context('spawn')
        self.ready, child_ready = context.Pipe(duplex=False)
        self.addCleanup(self.ready.close)
        self.process = context.Process(target=serve_dpi, args=(child_ready, self.path))
        try:
            self.process.start()
        except BaseException:
            self.process.close()
            self.process = None
            raise
        finally:
            child_ready.close()
        self.assertTrue(self.ready.poll(10))
        self.assertIsNone(self.ready.recv())
        self.controller = dbus.Interface(dbus.SessionBus().get_object('org.razer', '/test/dock'), 'test.fixture')
        self.controller.settle()

    def test_actual_passive_notification_preserves_durable_pending_intent_without_rf_or_restore(self):
        handle = RazerMouse('NAGA123').dock_settings
        with self.assertRaises(dbus.DBusException):
            self.controller.setState('unknown', 1)
        with self.assertRaises(dbus.DBusException):
            handle.write('mouse_dpi', (3200, 3200))
        self.controller.setState('up', 1)
        saved, reads = str(self.controller.saved()), int(self.controller.identityReads())
        self.assertTrue(self.controller.observeFrame(frame()))
        state = handle.state('mouse_dpi')
        self.assertEqual(state['requested'], (3200, 3200))
        self.assertEqual(state['observed'], (800, 1600))
        self.assertTrue(state['pending'])
        self.assertTrue(state['requested_persisted'])
        self.assertEqual(str(self.controller.saved()), saved)
        self.assertEqual(int(self.controller.identityReads()), reads)
        self.assertEqual(list(self.controller.writes()), [])

    def test_explicit_write_fences_old_report_and_new_equal_report_does_not_rewrite_intent(self):
        handle = RazerMouse('NAGA123').dock_settings
        self.controller.observeFrame(frame(10))
        handle.write('mouse_dpi', (3200, 3200))
        saved, reads = str(self.controller.saved()), int(self.controller.identityReads())
        self.controller.observeFrame(frame(10))
        self.assertEqual(handle.state('mouse_dpi')['observed'], (3200, 3200))
        self.controller.observeFrame(frame(11))
        state = handle.state('mouse_dpi')
        self.assertEqual(state['observed'], (800, 1600))
        self.assertTrue(state['pending'])
        self.assertEqual(str(self.controller.saved()), saved)
        self.assertEqual(int(self.controller.identityReads()), reads)
        self.assertEqual(list(self.controller.writes()), ['mouse_dpi'])

    def test_wrong_identity_and_malformed_passive_data_do_not_rebind_or_request_rf(self):
        mouse = RazerMouse('NAGA123')
        handle = mouse.dock_settings
        reads = int(self.controller.identityReads())
        for value in (frame(generation=2), '800:1600\n', frame().replace('NAGA123', 'OTHER')):
            self.controller.observeFrame(value)
            self.assertIsNone(handle.state('mouse_dpi')['observed'])
            self.assertEqual(mouse.transport_info['generation'], handle.generation)
        self.assertEqual(int(self.controller.identityReads()), reads)

    def test_unknown_child_is_not_made_ready_by_an_announcement(self):
        mouse = RazerMouse('NAGA123')
        handle = mouse.dock_settings
        with self.assertRaises(dbus.DBusException):
            self.controller.setState('unknown', 1)
        reads = int(self.controller.identityReads())
        self.assertFalse(self.controller.observeFrame(frame()))
        self.assertIsNone(handle.state('mouse_dpi')['observed'])
        with self.assertRaises(dbus.DBusException):
            _ = mouse.transport_info
        self.assertEqual(int(self.controller.identityReads()), reads)

    def test_glib_stays_responsive_during_a_blocked_passive_sample(self):
        self.controller.holdPassive()
        results, errors = [], []

        def notify():
            bus = dbus.SessionBus(private=True)
            try:
                controller = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                results.append(bool(controller.observeFrame(frame())))
            except BaseException as error:
                errors.append(error)
            finally:
                bus.close()
        worker = threading.Thread(target=notify)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'dpi-held')
            self.assertTrue(self.controller.ping(timeout=2))
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [True])
