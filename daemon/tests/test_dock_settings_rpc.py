# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual generation-bound service/owned backend, scripted sysfs and real intent file."""

import errno
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests import test_dock_lifecycle as lifecycle_harness
from daemon.tests.test_dock_transport import PARENT, ScriptIO, payload, samples
from openrazer.client.dock_settings import parse_setting_state
from openrazer_daemon.dbus_services.dock_settings import DockNagaSettingsService
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.misc.dock_cohort import DockSettingsCohort
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockSetting


class DockSettingsRPCTest(unittest.TestCase):
    state: DeviceLifecycle
    manager: DockLifecycle
    parent: DeviceIdentity
    io: ScriptIO
    bus: dict
    services: list
    lock: threading.RLock
    outside_lock = lifecycle_harness.DockLifecycleTest.outside_lock
    control_factory = lifecycle_harness.DockLifecycleTest.control_factory
    discovery = lifecycle_harness.DockLifecycleTest.discovery
    refresh = lifecycle_harness.DockLifecycleTest.refresh

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='settings-rpc-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'intent.json'
        lifecycle_harness.DockLifecycleTest.setUp(self)
        self.cohort = DockSettingsCohort(self.state, str(self.path))
        self.manager._settings = self.cohort.start().result(3)
        self.expected_close = True
        self.patches = []

        def publish(service):
            self.outside_lock()
            self.assertNotIn(service._session.target.serial, self.bus)
            self.bus[service._session.target.serial] = service

        def unpublish(service):
            self.outside_lock()
            if self.bus.get(service._session.target.serial) is service:
                del self.bus[service._session.target.serial]
        for name, callback in (('_publish_dbus', publish), ('_unpublish_dbus', unpublish)):
            patcher = patch.object(DBusService, name, callback)
            patcher.start()
            self.patches.append(patcher)
        self.identity = self.refresh().result(3)
        self.service = self.services[-1]
        self.callbacks = queue.Queue()
        self.service._replies.idle_add = self.callbacks.put
        self.io.calls.clear()

    def factory(self, session, ready):
        self.outside_lock()
        service = DockNagaSettingsService(session, ready, 'test', self.manager)
        self.services.append(service)
        return service

    def cleanup(self):
        try:
            result = []
            worker = threading.Thread(target=lambda: result.append(self.manager.close()))
            worker.start()
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(result, [self.expected_close])
            self.assertEqual(list(self.io.script), [])
            self.assertEqual(self.state.quarantined, {})
            self.assertEqual(self.state.workers, set())
            self.assertEqual(self.bus, {})
        finally:
            self.cohort.close()
            for patcher in self.patches:
                patcher.stop()

    def join_jobs(self):
        with self.state.lock:
            workers = list(self.manager._workers)
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def rpc(self, method, setting, values=None, *, generation=None, error=None):
        reply, failure = Mock(), Mock()
        args = [self.identity.generation if generation is None else generation, setting.value]
        if values is not None:
            args.append(values)
        getattr(self.service, method)(*args, reply=reply, failure=failure)
        if not failure.called:
            self.callbacks.get(timeout=3)()
        self.join_jobs()
        if error is not None:
            reply.assert_not_called()
            self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.' + error)
            return None
        failure.assert_not_called()
        return parse_setting_state(reply.call_args.args[0], self.identity.serial, self.identity.generation, setting.value)

    def write_script(self, setting, values):
        self.io.up()
        self.io.step('write', setting.value, payload(values))
        self.io.up()

    def test_all_vectors_persist_requested_only_and_return_exact_native_state(self):
        for setting, values in samples().items():
            self.write_script(setting, values)
            result = self.rpc('writeSetting', setting, values)
            self.assertEqual(result['requested'], values)
            self.assertTrue(result['requested_persisted'])
            self.assertFalse(result['pending'])
            self.assertEqual(result['observed'], None if setting is DockSetting.LIGHTING else values)
            self.assertEqual(result['observation_status'], 'acknowledged' if setting is DockSetting.LIGHTING else 'confirmed')
        document = json.loads(self.path.read_text())
        self.assertEqual(len(document['requests']), 10)
        self.assertTrue(all(set(request) == {'serial', 'setting', 'values'} for request in document['requests']))

    def test_read_is_hardware_observation_and_snapshot_is_query_free(self):
        self.io.up()
        self.io.step('read', 'mouse_poll_rate', payload((1000,)))
        self.io.up()
        result = self.rpc('readSetting', DockSetting.POLL_RATE)
        self.assertEqual(result['observed'], (1000,))
        self.assertIsNone(result['requested'])
        before = list(self.io.calls)
        with patch('builtins.open', side_effect=AssertionError('Snapshot file I/O')):
            self.assertEqual(self.rpc('getSettingState', DockSetting.POLL_RATE), result)
        self.assertEqual(self.io.calls, before)
        self.assertFalse(self.path.exists())

    def test_stale_generation_and_invalid_vector_do_not_mutate_intent_or_query(self):
        self.rpc('writeSetting', DockSetting.POLL_RATE, (8000,), generation=self.identity.generation + 1, error='StaleRegistration')
        self.rpc('writeSetting', DockSetting.DPI, (True, 800), error='InvalidArgument')
        self.rpc('writeSetting', DockSetting.POLL_RATE, (3000,), error='InvalidArgument')
        self.assertIsNone(self.cohort.store.requested('NAGA123', DockSetting.POLL_RATE))
        self.assertEqual(self.io.calls, [])
        self.assertFalse(self.path.exists())

    def test_lighting_has_no_visual_readback_and_missing_restore_has_no_default(self):
        self.rpc('readSetting', DockSetting.LIGHTING, error='NotSupported')
        self.rpc('restoreSetting', DockSetting.POLL_RATE, error='NotReady')
        self.assertEqual(self.io.calls, [])

    def test_storage_failure_precedes_device_write_and_requires_explicit_restore(self):
        with patch.object(self.cohort.store, '_write_payload', side_effect=OSError(errno.ENOSPC, 'No space')):
            self.rpc('writeSetting', DockSetting.POLL_RATE, (8000,), error='Unavailable')
        self.assertEqual(self.io.calls, [])
        result = self.rpc('getSettingState', DockSetting.POLL_RATE)
        self.assertTrue(result['pending'])
        self.assertFalse(result['requested_persisted'])
        self.write_script(DockSetting.POLL_RATE, (8000,))
        result = self.rpc('restoreSetting', DockSetting.POLL_RATE)
        self.assertTrue(result['requested_persisted'])
        self.assertFalse(result['pending'])

    def test_unknown_accepts_durable_intent_and_state_without_automatic_restore(self):
        self.io.step('read', 'mouse_connected', OSError(errno.EAGAIN, 'Unknown'))
        with self.assertRaises(OSError):
            self.manager.refresh(self.parent, '/fake/' + PARENT).result(3)
        self.rpc('writeSetting', DockSetting.POLL_RATE, (8000,), error='NotReady')
        result = self.rpc('getSettingState', DockSetting.POLL_RATE)
        self.assertTrue(result['requested_persisted'])
        self.assertTrue(result['pending'])
        self.discovery()
        self.manager.refresh(self.parent, '/fake/' + PARENT).result(3)
        self.assertTrue(self.rpc('getSettingState', DockSetting.POLL_RATE)['pending'])

    def test_external_change_blocks_restore_of_already_persisted_intent_before_device_io(self):
        self.write_script(DockSetting.POLL_RATE, (8000,))
        self.rpc('writeSetting', DockSetting.POLL_RATE, (8000,))
        self.cohort.store.invalidate(self.identity)
        self.assertTrue(self.rpc('getSettingState', DockSetting.POLL_RATE)['requested_persisted'])
        self.path.write_bytes(b'external user work')
        self.expected_close = False  # Shutdown reports the storage failure but still drains all resources.
        before = list(self.io.calls)
        self.rpc('restoreSetting', DockSetting.POLL_RATE, error='PersistenceUnavailable')
        self.assertEqual(self.io.calls, before)
        state = self.rpc('getSettingState', DockSetting.POLL_RATE)
        self.assertEqual(state['requested'], (8000,))
        self.assertTrue(state['pending'])
        self.assertFalse(state['requested_persisted'])
        self.assertTrue(self.manager._ready(*self.manager._capture_setting(self.identity)))
        self.assertEqual(self.path.read_bytes(), b'external user work')

    def test_reply_bound_includes_queued_glib_completions_and_retirement_needs_no_glib(self):
        failures = []
        for _ in range(16):
            failure = Mock()
            failures.append(failure)
            self.service.getSettingState(self.identity.generation, 'mouse_dpi', reply=Mock(), failure=failure)
        busy = Mock()
        self.service.getSettingState(self.identity.generation, 'mouse_dpi', reply=Mock(), failure=busy)
        self.assertEqual(busy.call_args.args[0].get_dbus_name(), 'org.razer.Error.Busy')
        self.manager.detach(self.parent).result(3)
        self.assertEqual(self.service._replies.calls, {})
        for _ in range(16):
            self.callbacks.get(timeout=2)()
        self.assertTrue(all(failure.call_args.args[0].get_dbus_name() == 'org.razer.Error.StaleRegistration' for failure in failures))

    def test_queued_backend_jobs_can_reject_after_cleanup_without_gate_deadlock(self):
        failure = Mock()
        with self.state.gate(PARENT + '/slot1'):
            self.service.readSetting(self.identity.generation, 'mouse_dpi', reply=Mock(), failure=failure)
            detached = self.manager.detach(self.parent)
        detached.result(3)
        self.callbacks.get(timeout=3)()
        self.join_jobs()
        self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.StaleRegistration')
        self.assertEqual(self.io.calls, [])

    def test_dispatching_completion_drains_before_unpublication_without_collection_lock(self):
        entered, release = threading.Event(), threading.Event()
        errors = []

        def reply(_value):
            self.assertFalse(self.lock._is_owned())
            entered.set()
            if not release.wait(3):
                errors.append('Missing completion release')
        self.service.getSettingState(self.identity.generation, 'mouse_dpi', reply=reply, failure=Mock())
        dispatch = threading.Thread(target=self.callbacks.get(timeout=2))
        dispatch.start()
        try:
            self.assertTrue(entered.wait(2))
            detached = self.manager.detach(self.parent)
            self.assertFalse(detached.done())
            self.assertIn('NAGA123', self.bus)
        finally:
            release.set()
            dispatch.join(3)
        detached.result(3)
        self.assertEqual(errors, [])
        self.assertNotIn('NAGA123', self.bus)

    def test_stale_proxy_generation_cannot_write_through_reused_object_path(self):
        old = self.identity
        self.manager.detach(self.parent).result(3)
        self.identity = self.refresh().result(3)
        self.service = self.services[-1]
        self.service._replies.idle_add = self.callbacks.put
        self.io.calls.clear()
        self.rpc('writeSetting', DockSetting.POLL_RATE, (8000,), generation=old.generation, error='StaleRegistration')
        self.assertEqual(self.io.calls, [])
        self.assertFalse(self.path.exists())
