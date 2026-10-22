# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual owned settings jobs/store/session against independent sysfs scripts."""

import errno
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from daemon.tests import test_dock_lifecycle as lifecycle_harness
from daemon.tests.test_dock_transport import PARENT, TARGET
from daemon.tests.test_dock_transport import samples
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle, MAX_DOCK_SETTING_JOBS
from openrazer_daemon.misc.dock_settings import DockSettingsStore
from openrazer_daemon.misc.dock_transport import DockSetting, DockTarget


def payload(values, target=TARGET):
    return target.header() + b':' + b':'.join(str(value).encode('ascii') for value in values) + b'\n'


class DockSettingRequestTest(unittest.TestCase):
    io: lifecycle_harness.ScriptIO
    manager: DockLifecycle
    services: list
    parent: DeviceIdentity
    state: DeviceLifecycle
    collection: DeviceCollection
    bus: dict
    lock: object

    # Reuse fixture primitives, not the base's test methods or driver logic.
    outside_lock = lifecycle_harness.DockLifecycleTest.outside_lock
    control_factory = lifecycle_harness.DockLifecycleTest.control_factory
    factory = lifecycle_harness.DockLifecycleTest.factory
    cleanup = lifecycle_harness.DockLifecycleTest.cleanup
    discovery = lifecycle_harness.DockLifecycleTest.discovery
    refresh = lifecycle_harness.DockLifecycleTest.refresh
    assert_error = lifecycle_harness.DockLifecycleTest.assert_error
    block = staticmethod(lifecycle_harness.DockLifecycleTest.block)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dock-intent-')
        self.addCleanup(temporary.cleanup)  # Runs after owned worker/store drain.
        self.path = Path(temporary.name) / 'requested.json'
        test = self

        class CheckedStore(DockSettingsStore):
            def flush(self):
                test.outside_lock()
                return super().flush()
        self.store = CheckedStore(self.path)
        with patch('openrazer_daemon.misc.dock_lifecycle.DockSettingsStore', return_value=self.store):
            lifecycle_harness.DockLifecycleTest.setUp(self)
        self.identity = self.refresh().result(3)
        self.io.calls.clear()

    def write_script(self, values, setting=DockSetting.POLL_RATE, target=TARGET):
        self.io.up()
        self.io.step('write', setting.value, payload(values, target))
        self.io.up()

    def read_script(self, values, setting=DockSetting.POLL_RATE):
        self.io.up()
        self.io.step('read', setting.value, payload(values))
        self.io.up()

    def test_write_confirms_only_after_kernel_success_and_persists_intent_only(self):
        self.write_script((8000,))
        result = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)).result(3)
        self.assertEqual(result.requested, (8000,))
        self.assertEqual(result.observed, (8000,))
        self.assertEqual(result.observation_status, 'confirmed')
        self.assertFalse(result.pending)
        self.assertTrue(result.requested_persisted)
        self.assertEqual(json.loads(self.path.read_bytes()), {'schema_version': 1, 'requests': [
            {'serial': TARGET.serial, 'setting': 'mouse_poll_rate', 'values': [8000]}]})
        self.assertEqual([operation for operation, _, _ in self.io.calls], ['read', 'write', 'read'])
        self.assertIs(self.services[0].ready(), self.identity)

    def test_all_supported_vectors_use_async_guarded_io_without_clamping(self):
        for setting, values in samples().items():
            with self.subTest(setting=setting):
                self.write_script(values, setting)
                result = self.manager.write_setting(self.identity, setting, values).result(3)
                self.assertFalse(result.pending)
                if setting is not DockSetting.LIGHTING:
                    self.read_script(values, setting)
                    result = self.manager.read_setting(self.identity, setting).result(3)
                    self.assertEqual(result.observed, values)
                    self.assertFalse(result.pending)

    def test_read_reports_hardware_not_requested_or_default_and_never_overwrites_intent(self):
        intent = self.store.request(TARGET.serial, DockSetting.POLL_RATE, (8000,))
        self.read_script((1000,))
        result = self.manager.read_setting(self.identity, DockSetting.POLL_RATE).result(3)
        self.assertEqual(result.observed, (1000,))
        self.assertEqual(result.requested, (8000,))
        self.assertEqual(result.observation_status, 'observed')
        self.assertTrue(result.pending)
        self.assertIs(self.store.requested(TARGET.serial, DockSetting.POLL_RATE), intent)
        self.assertEqual(self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE), result)
        self.assertFalse(self.path.exists(), 'A hardware read rewrote requested persistence')

    def test_uncertain_write_keeps_pending_intent_and_requires_explicit_revalidation_restore(self):
        self.io.up()
        self.io.step('write', 'mouse_poll_rate', OSError(errno.ETIMEDOUT, 'May have physically changed'))
        self.assert_error(self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)), errno.ETIMEDOUT)
        result = self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE)
        self.assertEqual(result.requested, (8000,))
        self.assertIsNone(result.observed)
        self.assertEqual(result.observation_status, 'unconfirmed')
        self.assertTrue(result.pending)
        self.assertTrue(result.requested_persisted)
        self.assertIsNone(self.services[0].ready())
        self.assert_error(self.manager.restore_setting(self.identity, DockSetting.POLL_RATE), errno.EAGAIN)
        self.assertIs(self.refresh(new=False).result(3), self.identity)
        self.write_script((8000,))
        result = self.manager.restore_setting(self.identity, DockSetting.POLL_RATE).result(3)
        self.assertFalse(result.pending)
        self.assertEqual(result.observed, (8000,))

    def test_unknown_route_accepts_durable_intent_but_does_no_setting_io(self):
        self.io.step('read', 'mouse_connected', OSError(errno.EAGAIN, 'Unknown'))
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EAGAIN)
        self.io.calls.clear()
        self.assert_error(self.manager.write_setting(self.identity, DockSetting.DPI, (50000, 100)), errno.EAGAIN)
        result = self.manager.setting_snapshot(self.identity, DockSetting.DPI)
        self.assertEqual(result.requested, (50000, 100))
        self.assertTrue(result.pending)
        self.assertTrue(result.requested_persisted)
        self.assertEqual(self.io.calls, [])

    def test_persistence_failure_precedes_hardware_and_does_not_invalidate_ready_identity(self):
        with patch.object(self.store, 'flush', side_effect=OSError(errno.ENOSPC, 'No space')):
            self.assert_error(self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)), errno.ENOSPC)
        result = self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE)
        self.assertTrue(result.pending)
        self.assertFalse(result.requested_persisted)
        self.assertIs(self.services[0].ready(), self.identity)
        self.assertEqual(self.io.calls, [])

    def test_directory_sync_failure_is_not_durable_success_and_blocks_physical_write(self):
        original = os.fsync
        calls = []

        def sync(descriptor):
            calls.append(descriptor)
            if len(calls) == 2:
                raise OSError(errno.EIO, 'Unconfirmed directory durability')
            return original(descriptor)
        with patch('openrazer_daemon.misc.dock_settings.os.fsync', side_effect=sync):
            self.assert_error(self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)), errno.EIO)
        result = self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE)
        self.assertTrue(result.pending)
        self.assertFalse(result.requested_persisted)
        self.assertIsNone(result.observed)
        self.assertIs(self.services[0].ready(), self.identity)
        self.assertEqual(self.io.calls, [])
        self.assertEqual(json.loads(self.path.read_bytes())['requests'][0]['values'], [8000])
        with self.assertRaises(AttributeError):
            self.manager.settings = DockSettingsStore()

    def test_invalid_or_stale_requests_do_not_change_intent_or_do_io(self):
        for values in ((250,), (True,), ('8000',), [8000], (), (8000, 0)):
            with self.assertRaises(ValueError):
                self.manager.write_setting(self.identity, DockSetting.POLL_RATE, values).result(3)
        clone = DeviceIdentity(self.identity.route, self.identity.serial, self.identity.generation)
        self.assert_error(self.manager.write_setting(clone, DockSetting.POLL_RATE, (8000,)), errno.ESTALE)
        self.assertIsNone(self.store.requested(TARGET.serial, DockSetting.POLL_RATE))
        self.assertEqual(self.io.calls, [])
        self.assertFalse(self.path.exists())

    def test_superseded_queued_write_is_never_sent_or_saved_as_success(self):
        gate = self.state.gate(PARENT + '/slot1')
        with gate:
            old = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (1000,))
            new = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
            self.write_script((8000,))
        self.assert_error(old, errno.ESTALE)
        self.assertEqual(new.result(3).observed, (8000,))
        self.assertEqual(sum(operation == 'write' for operation, _, _ in self.io.calls), 1)
        self.assertEqual(json.loads(self.path.read_bytes())['requests'][0]['values'], [8000])

    def test_newer_intent_during_inflight_write_cannot_be_masked_by_old_success(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(data):
            self.assertEqual(data, payload((1000,)))
            self.block(entered, release)
        self.io.up()
        self.io.step('write', 'mouse_poll_rate', blocked)
        self.io.up()
        old = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (1000,))
        try:
            self.assertTrue(entered.wait(2))
            self.write_script((8000,))
            new = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
        finally:
            release.set()
        self.assert_error(old, errno.ESTALE)
        result = new.result(3)
        self.assertFalse(result.pending)
        self.assertEqual(result.requested, (8000,))
        self.assertEqual(result.observed, (8000,))

    def test_read_finishing_after_new_intent_preserves_pending_request(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(_data):
            self.block(entered, release)
            return payload((1000,))
        self.io.up()
        self.io.step('read', 'mouse_poll_rate', blocked)
        self.io.up()
        reading = self.manager.read_setting(self.identity, DockSetting.POLL_RATE)
        try:
            self.assertTrue(entered.wait(2))
            self.write_script((8000,))
            writing = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
        finally:
            release.set()
        result = reading.result(3)
        self.assertEqual(result.observed, (1000,))
        self.assertEqual(result.requested, (8000,))
        self.assertTrue(result.pending)
        self.assertFalse(writing.result(3).pending)

    def test_retirement_during_write_does_not_confirm_or_retry_on_new_registration(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(_data):
            self.block(entered, release)
        self.io.up()
        self.io.step('write', 'mouse_poll_rate', blocked)
        future = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
        try:
            self.assertTrue(entered.wait(2))
            cleanup = self.manager.detach(self.parent)
        finally:
            release.set()
        self.assert_error(future, errno.ESTALE)
        cleanup.result(3)
        result = self.store.snapshot(self.identity, DockSetting.POLL_RATE)
        self.assertIsNone(result.observed)
        self.assertTrue(result.pending)
        target = DockTarget(TARGET.instance, TARGET.generation + 1, TARGET.serial)
        new = self.refresh(target).result(3)
        self.assertEqual(sum(operation == 'write' for operation, _, _ in self.io.calls), 1)
        self.write_script((8000,), target=target)
        self.assertFalse(self.manager.restore_setting(new, DockSetting.POLL_RATE).result(3).pending)

    def test_queued_write_after_detach_persists_intent_without_any_physical_write(self):
        gate = self.state.gate(PARENT + '/slot1')
        with gate:
            future = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
            cleanup = self.manager.detach(self.parent)
        self.assert_error(future, errno.ESTALE)
        cleanup.result(3)
        self.assertEqual(self.io.calls, [])
        self.assertTrue(self.store.snapshot(self.identity, DockSetting.POLL_RATE).pending)
        self.assertEqual(json.loads(self.path.read_bytes())['requests'][0]['values'], [8000])

    def test_setting_queue_is_bounded_and_busy_write_remains_explicitly_pending(self):
        gate = self.state.gate(PARENT + '/slot1')
        with gate:
            reads = [self.manager.read_setting(self.identity, DockSetting.POLL_RATE) for _ in range(MAX_DOCK_SETTING_JOBS)]
            self.assert_error(self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)), errno.EBUSY)
            with self.lock:
                self.assertEqual(self.manager._parents[PARENT].child.setting_jobs, MAX_DOCK_SETTING_JOBS)
            for _ in reads:
                self.read_script((1000,))
        for future in reads:
            self.assertTrue(future.result(3).pending)
        self.assertEqual(self.store.requested(TARGET.serial, DockSetting.POLL_RATE).values, (8000,))
        self.assertFalse(any(operation == 'write' for operation, _, _ in self.io.calls))
        with self.lock:
            workers = list(self.manager._workers)
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        with self.lock:
            self.assertEqual(self.manager._parents[PARENT].child.setting_jobs, 0)

    def test_admission_slot_is_retained_until_future_callbacks_finish(self):
        entered, release = threading.Event(), threading.Event()
        callback_entered, callback_release = threading.Event(), threading.Event()

        def blocked(_data):
            self.block(entered, release)
            return payload((1000,))

        def callback(_future):
            self.block(callback_entered, callback_release)
        self.io.up()
        self.io.step('read', 'mouse_poll_rate', blocked)
        self.io.up()
        future = self.manager.read_setting(self.identity, DockSetting.POLL_RATE)
        reads = []
        over_admitted = False
        try:
            self.assertTrue(entered.wait(2))
            future.add_done_callback(callback)
            release.set()
            self.assertTrue(callback_entered.wait(2))
            with self.state.gate(PARENT + '/slot1'):
                for _ in range(MAX_DOCK_SETTING_JOBS - 1):
                    self.read_script((1000,))
                    reads.append(self.manager.read_setting(self.identity, DockSetting.POLL_RATE))
                rejected = self.manager.read_setting(self.identity, DockSetting.POLL_RATE)
                over_admitted = not rejected.done()
                if over_admitted:
                    # Drain even a deliberately broken draft before reporting
                    # the admission failure; do not leave scripted work behind.
                    self.read_script((1000,))
                    reads.append(rejected)
                else:
                    self.assert_error(rejected, errno.EBUSY)
        finally:
            release.set()
            callback_release.set()
        future.result(3)
        for reading in reads:
            reading.result(3)
        self.assertFalse(over_admitted, 'Callback-held worker released its admission slot too early')

    def test_confirmed_down_after_write_retires_child_without_cleanup_query(self):
        self.io.up()
        self.io.step('write', 'mouse_poll_rate', payload((8000,)))
        self.io.step('read', 'mouse_connected', b'0\n')
        self.assert_error(self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,)), errno.ENOTCONN)
        self.assertNotIn(TARGET.serial, self.collection)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertTrue(self.store.snapshot(self.identity, DockSetting.POLL_RATE).pending)

    def test_lighting_ack_is_not_an_observed_visual_effect(self):
        values = (0, 1, 0, 128, 255)
        self.write_script(values, DockSetting.LIGHTING)
        result = self.manager.write_setting(self.identity, DockSetting.LIGHTING, values).result(3)
        self.assertEqual(result.observation_status, 'acknowledged')
        self.assertIsNone(result.observed)
        self.assertFalse(result.pending)
        self.assert_error(self.manager.read_setting(self.identity, DockSetting.LIGHTING), errno.EOPNOTSUPP)
        self.assertEqual(set(json.loads(self.path.read_bytes())['requests'][0]), {'serial', 'setting', 'values'})

    def test_restore_without_intent_does_not_choose_a_default(self):
        self.assert_error(self.manager.restore_setting(self.identity, DockSetting.POLL_RATE), errno.ENODATA)
        self.assert_error(self.manager.restore_setting(self.identity, DockSetting.DPI), errno.ENODATA)
        self.assertEqual(self.io.calls, [])

    def test_failed_worker_start_keeps_intent_for_shutdown_flush(self):
        with patch('openrazer_daemon.misc.dock_lifecycle.threading.Thread.start', side_effect=RuntimeError('No worker')):
            future = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
        with self.assertRaisesRegex(RuntimeError, 'No worker'):
            future.result(3)
        result = self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE)
        self.assertTrue(result.pending)
        self.assertFalse(result.requested_persisted)
        self.assertEqual(self.io.calls, [])

    def test_failed_worker_construction_releases_admission_and_keeps_pending_intent(self):
        with patch('openrazer_daemon.misc.dock_lifecycle.threading.Thread', side_effect=RuntimeError('Cannot construct worker')):
            future = self.manager.write_setting(self.identity, DockSetting.POLL_RATE, (8000,))
        with self.assertRaisesRegex(RuntimeError, 'Cannot construct worker'):
            future.result(3)
        with self.lock:
            self.assertEqual(self.manager._parents[PARENT].child.setting_jobs, 0)
        self.assertTrue(self.manager.setting_snapshot(self.identity, DockSetting.POLL_RATE).pending)
        self.assertEqual(self.io.calls, [])
        self.write_script((8000,))
        self.assertFalse(self.manager.restore_setting(self.identity, DockSetting.POLL_RATE).result(3).pending)
