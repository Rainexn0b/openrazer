# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual daemon/native settings client and isolated file, on a private bus only."""

import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse
from pylib.tests.integration_tests import test_dock_discovery as event_harness
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


class SettingsDaemon(event_harness.EventDaemon):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, _candidate_dock_settings=True, _candidate_dock_intent_path=str(getattr(self.fixture, 'intent_path')), **kwargs)


class SettingsFixture(event_harness.DiscoveryFixture):
    def bootstrap(self):
        self.intent_path = Path(os.environ['OPENRAZER_TEST_INTENT_PATH'])
        with patch.object(event_harness, 'EventDaemon', SettingsDaemon):
            super().bootstrap()
        self.fake.set('mouse_poll_rate', '1:1:1:1:00e8:NAGA123:1000\n')
        self.fake.set('mouse_dpi', '1:1:1:1:00e8:NAGA123:800:800\n')
        self.setting_writes = []
        self.hold_write = False
        self.fail_write = False
        control = self.manager.children._parents[self.root.name].control
        write = control._io.write

        def instrumented(name, payload):
            if self.state.lock._is_owned():
                raise RuntimeError('Setting I/O under collection lock')
            self.setting_writes.append(name)
            if self.hold_write:
                self.hold_write = False
                self.ready.send('setting-held')
                if not self.release.wait(5):
                    raise RuntimeError('Missing setting release')
            if self.fail_write:
                raise OSError(5, 'Uncertain physical write')
            write(name, payload)
        control._io.write = instrumented

    @dbus.service.method('test.fixture', out_signature='as')
    def writes(self):
        return self.setting_writes

    @dbus.service.method('test.fixture')
    def holdSetting(self):
        self.release.clear()
        self.hold_write = True

    @dbus.service.method('test.fixture', in_signature='b')
    def failSetting(self, enabled):
        self.fail_write = bool(enabled)

    @dbus.service.method('test.fixture', out_signature='s')
    def saved(self):
        return self.intent_path.read_text() if self.intent_path.exists() else ''

    @dbus.service.method('test.fixture', out_signature='s')
    def physicalPoll(self):
        return self.fake.get('mouse_poll_rate')

    @dbus.service.method('test.fixture')
    def externalStateChange(self):
        self.intent_path.write_text('external user work')


def serve_settings(ready, path):
    os.environ['OPENRAZER_TEST_INTENT_PATH'] = path
    lifecycle_harness.run_fixture(ready, SettingsFixture)


class DockSettingsBusTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py')
        temporary = tempfile.TemporaryDirectory(prefix='candidate-intent-bus-')
        self.addCleanup(temporary.cleanup)
        self.path = str(Path(temporary.name) / 'intent.json')
        self.process = None
        self.addCleanup(self.stop_fixture)
        self.start_fixture()

    def start_fixture(self):
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        context = multiprocessing.get_context('spawn')
        self.ready, child_ready = context.Pipe(duplex=False)
        self.addCleanup(self.ready.close)
        self.process = context.Process(target=serve_settings, args=(child_ready, self.path))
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

    def stop_fixture(self):
        if self.process is not None:
            lifecycle_harness.DockLifecycleBusTest.stop_fixture(self)
            self.process = None

    def test_native_client_reads_and_writes_with_requested_only_durable_state(self):
        mouse = RazerMouse('NAGA123')
        self.assertTrue(mouse.has('dock_settings'))
        self.assertEqual(mouse.supported_poll_rates, [125, 500, 1000, 2000, 4000, 8000])
        self.assertFalse(mouse.has('dpi'))  # No legacy unversioned setters are retrofitted.
        settings = mouse.dock_settings
        self.assertEqual(settings.read('mouse_poll_rate')['observed'], (1000,))
        result = settings.write('mouse_poll_rate', (8000,))
        self.assertEqual(result['requested'], (8000,))
        self.assertEqual(result['observed'], (8000,))
        self.assertTrue(result['requested_persisted'])
        self.assertFalse(result['pending'])
        settings.write('mouse_dpi', (50000, 100))
        self.assertEqual(settings.read('mouse_dpi')['observed'], (50000, 100))
        ack = settings.write('mouse_lighting', (0, 1, 1, 2, 3))
        self.assertEqual(ack['observation_status'], 'acknowledged')
        self.assertIsNone(ack['observed'])
        document = json.loads(str(self.controller.saved()))
        self.assertTrue(all(set(item) == {'serial', 'setting', 'values'} for item in document['requests']))

    def test_real_restart_loads_pending_intent_without_restore_and_old_owner_is_not_followed(self):
        old = RazerMouse('NAGA123').dock_settings
        old.write('mouse_poll_rate', (8000,))
        self.stop_fixture()
        self.start_fixture()
        current = RazerMouse('NAGA123').dock_settings
        result = current.state('mouse_poll_rate')
        self.assertEqual(result['requested'], (8000,))
        self.assertTrue(result['requested_persisted'])
        self.assertTrue(result['pending'])
        self.assertIsNone(result['observed'])
        self.assertEqual(list(self.controller.writes()), [])
        self.assertTrue(str(self.controller.physicalPoll()).endswith(':1000\n'))
        with self.assertRaises(dbus.DBusException):
            old.state('mouse_poll_rate')
        result = current.restore('mouse_poll_rate')
        self.assertFalse(result['pending'])
        self.assertEqual(result['observed'], (8000,))
        self.assertEqual(list(self.controller.writes()), ['mouse_poll_rate'])

    def test_unknown_and_physical_failure_preserve_intent_without_automatic_retry(self):
        settings = RazerMouse('NAGA123').dock_settings
        self.controller.failSetting(True)
        with self.assertRaises(dbus.DBusException):
            settings.write('mouse_poll_rate', (8000,))
        result = settings.state('mouse_poll_rate')
        self.assertEqual(result['observation_status'], 'unconfirmed')
        self.assertTrue(result['pending'])
        self.assertTrue(result['requested_persisted'])
        self.controller.failSetting(False)
        self.controller.setState('up', 1)
        self.assertTrue(settings.state('mouse_poll_rate')['pending'])
        self.assertEqual(list(self.controller.writes()), ['mouse_poll_rate'])
        self.assertFalse(settings.restore('mouse_poll_rate')['pending'])

    def test_generation_replacement_rejects_stale_client_before_intent_change(self):
        old = RazerMouse('NAGA123').dock_settings
        self.controller.setState('up', 2)
        with self.assertRaises(dbus.DBusException) as raised:
            old.write('mouse_poll_rate', (8000,))
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.StaleRegistration')
        self.assertEqual(str(self.controller.saved()), '')
        self.assertEqual(list(self.controller.writes()), [])

    def test_external_storage_work_is_not_overwritten_or_misreported_as_route_change(self):
        settings = RazerMouse('NAGA123').dock_settings
        settings.write('mouse_poll_rate', (4000,))
        self.controller.externalStateChange()
        with self.assertRaises(dbus.DBusException) as raised:
            settings.write('mouse_poll_rate', (8000,))
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.PersistenceUnavailable')
        self.assertEqual(str(self.controller.saved()), 'external user work')
        result = settings.state('mouse_poll_rate')
        self.assertTrue(result['pending'])
        self.assertFalse(result['requested_persisted'])
        self.assertEqual(list(self.controller.writes()), ['mouse_poll_rate'])

    def test_persisted_restore_rechecks_storage_before_any_physical_write(self):
        settings = RazerMouse('NAGA123').dock_settings
        settings.write('mouse_poll_rate', (4000,))
        self.controller.externalStateChange()
        with self.assertRaises(dbus.DBusException) as raised:
            settings.restore('mouse_poll_rate')
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.PersistenceUnavailable')
        self.assertEqual(list(self.controller.writes()), ['mouse_poll_rate'])
        self.assertEqual(str(self.controller.saved()), 'external user work')
        self.assertFalse(settings.state('mouse_poll_rate')['requested_persisted'])

    def test_glib_is_responsive_and_removal_fences_a_blocked_setting(self):
        self.controller.holdSetting()
        errors = []

        def write():
            bus = dbus.SessionBus(private=True)
            try:
                proxy = bus.get_object('org.razer', '/org/razer/device/NAGA123')
                metadata = dbus.Interface(proxy, 'razer.device.misc').getTransportInfo()
                interface = dbus.Interface(proxy, 'razer.device.dock.settings')
                interface.writeSetting(metadata['generation'], 'mouse_poll_rate', dbus.Array([8000], signature='q'))
            except dbus.DBusException as error:
                errors.append(error.get_dbus_name())
            finally:
                bus.close()
        worker = threading.Thread(target=write)
        worker.start()
        removal = None
        results, removal_errors = [], []

        def remove():
            bus = dbus.SessionBus(private=True)
            try:
                controller = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                results.append(bool(controller.removeParent()))
            except BaseException as error:
                removal_errors.append(error)
            finally:
                bus.close()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'setting-held')
            self.assertTrue(self.controller.ping(timeout=2))
            removal = threading.Thread(target=remove)
            removal.start()
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'parent-fenced')
            self.assertTrue(self.controller.ping(timeout=2))
        finally:
            self.controller.releaseWorker()
            worker.join(5)
            if removal is not None:
                removal.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(removal.is_alive())
        self.assertEqual(errors, ['org.razer.Error.StaleRegistration'])
        self.assertEqual(removal_errors, [])
        self.assertEqual(results, [True])
