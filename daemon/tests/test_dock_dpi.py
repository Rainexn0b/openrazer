# SPDX-License-Identifier: GPL-2.0-or-later

"""Identity/ordering/admission against real sessions and scripted passive files."""

import errno
import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from daemon.tests import test_dock_lifecycle as harness
from daemon.tests import test_dock_cohort as cohort_harness
from daemon.tests.test_dock_transport import PARENT, TARGET, payload
from openrazer_daemon.misc.dock_dpi import DockDPIAnnouncements
from openrazer_daemon.misc.dock_discovery import DockDiscovery
from openrazer_daemon.misc.device_lifecycle import DiscoveryGeneration
from openrazer_daemon.misc.dock_transport import DockSetting, DockTarget, parse_dpi_observation


def sample(sequence=1, values=(800, 1600), target=TARGET):
    return target.header() + f':{sequence}:{values[0]}:{values[1]}\n'.encode('ascii')


class DPIParserTest(unittest.TestCase):
    def test_exact_target_nonzero_sequence_and_dpi_bounds(self):
        for sequence in (1, (1 << 64) - 1):
            self.assertEqual(parse_dpi_observation(sample(sequence, (100, 50000))), (TARGET, sequence, (100, 50000)))

    def test_wrong_schema_canonical_width_shape_and_identity_are_rejected(self):
        invalid = [sample(0), sample(1 << 64), sample().replace(b':1:800', b':01:800'), sample(values=(99, 800)),
                   sample(values=(50001, 800)), sample()[:-1], sample() + b'\n', sample().replace(b'1:17:', b'2:17:'),
                   sample().replace(b':00e8:', b':00e7:'), sample().replace(b'NAGA123', b'bad'), sample().decode('ascii'), b'800:1600\n']
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(OSError) as error:
                parse_dpi_observation(data)
            self.assertEqual(error.exception.errno, errno.EPROTO)


class DockDPITest(unittest.TestCase):
    # Fields come from the unchanged lifecycle fixture.
    # pylint: disable=no-member
    outside_lock = harness.DockLifecycleTest.outside_lock
    control_factory = harness.DockLifecycleTest.control_factory
    factory = harness.DockLifecycleTest.factory
    cleanup = harness.DockLifecycleTest.cleanup
    discovery = harness.DockLifecycleTest.discovery
    refresh = harness.DockLifecycleTest.refresh

    def setUp(self):
        harness.DockLifecycleTest.setUp(self)
        self.identity = self.refresh().result(3)
        self.join_jobs()
        self.dpi = DockDPIAnnouncements(self.manager)
        self.manager.dpi_announcements = self.dpi
        self.io.calls.clear()

    def join_jobs(self):
        for _ in range(8):
            with self.state.lock:
                workers = list(self.manager._workers)
            if not workers:
                return
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.fail('Passive jobs did not quiesce')

    def script(self, data=None):
        self.io.up()
        self.io.step('read', 'mouse_dpi_observation', sample() if data is None else data)
        if not isinstance(data, BaseException) and (data is None or data == b'' or data.endswith(b'\n')):
            # Malformed and wrong-target reads fail before the final link read.
            try:
                target, _, _ = parse_dpi_observation(sample() if data is None else data)
            except OSError:
                return
            if target == TARGET:
                self.io.up()

    def announce(self, data=None):
        self.script(data)
        future = self.dpi.notify(self.parent)
        self.assertIsNotNone(future)
        result = future.result(3)
        self.join_jobs()
        return result

    def state_snapshot(self):
        return self.manager.setting_snapshot(self.identity, DockSetting.DPI)

    def write(self, values=(3200, 3200), fence=None, setting=DockSetting.DPI):
        self.io.up()
        self.io.step('write', setting.value, payload(values))
        self.io.up()
        self.script(sample(1) if fence is None else fence)
        return self.manager.write_setting(self.identity, setting, values).result(3)

    def test_passive_sample_observes_without_requests_persistence_or_rf_queries(self):
        state = self.announce(sample(1, (100, 50000)))
        self.assertEqual(state.observed, (100, 50000))
        self.assertIsNone(state.requested)
        self.assertEqual(state.observation_status, 'observed')
        self.assertTrue(all(name in ('mouse_connected', 'mouse_dpi_observation') and op == 'read' for op, name, _ in self.io.calls))
        self.assertFalse(state.requested_persisted)

    def test_pending_intent_is_not_replaced_or_cleared_even_by_an_equal_announcement(self):
        intent = self.manager.settings.request('NAGA123', DockSetting.DPI, (800, 1600))
        state = self.announce()
        self.assertEqual(state.requested, intent.values)
        self.assertTrue(state.pending)
        self.assertIs(self.manager.settings.requested('NAGA123', DockSetting.DPI), intent)
        self.assertFalse(state.requested_persisted)

    def test_write_fence_rejects_cached_and_reordered_samples_but_accepts_a_new_equal_report(self):
        self.announce(sample(5))
        state = self.write(fence=sample(6))
        self.assertEqual(state.observed, (3200, 3200))
        for sequence in (5, 6, 2):
            self.announce(sample(sequence))
            self.assertEqual(self.state_snapshot().observed, (3200, 3200))
            self.assertFalse(self.state_snapshot().pending)
        self.announce(sample(7))
        self.assertEqual(self.state_snapshot().observed, (800, 1600))
        self.assertEqual(self.state_snapshot().requested, (3200, 3200))
        self.assertTrue(self.state_snapshot().pending)

    def test_read_fence_prevents_old_cached_announcement_overwriting_a_new_rf_observation(self):
        self.io.up()
        self.io.step('read', 'mouse_dpi', payload((1600, 3200)))
        self.io.up()
        self.script(sample(8))
        state = self.manager.read_setting(self.identity, DockSetting.DPI).result(3)
        self.assertEqual(state.observed, (1600, 3200))
        self.announce(sample(8))
        self.assertEqual(self.state_snapshot().observed, (1600, 3200))

    def test_stage_write_also_fences_dpi_without_turning_stage_values_into_current_dpi(self):
        self.write((1, 1, 1600, 3200), fence=sample(9), setting=DockSetting.DPI_STAGES)
        self.announce(sample(9))
        self.assertIsNone(self.state_snapshot().observed)
        self.announce(sample(10))
        self.assertEqual(self.state_snapshot().observed, (800, 1600))

    def test_failed_fence_discards_one_rebase_sample_and_never_lowers_the_known_floor(self):
        self.announce(sample(10))
        self.write(fence=OSError(errno.ENODATA, 'No sample'))
        self.announce(sample(2))
        self.announce(sample(3))
        self.assertEqual(self.state_snapshot().observed, (3200, 3200))
        self.announce(sample(11))
        self.assertEqual(self.state_snapshot().observed, (800, 1600))

    def test_uncertain_dpi_write_rebases_old_cache_after_explicit_revalidation(self):
        self.io.up()
        self.io.step('write', 'mouse_dpi', OSError(errno.EIO, 'Uncertain write'))
        with self.assertRaises(OSError):
            self.manager.write_setting(self.identity, DockSetting.DPI, (3200, 3200)).result(3)
        self.assertEqual(self.state_snapshot().observation_status, 'unconfirmed')
        self.refresh(new=False).result(3)
        self.announce(sample(2))
        self.assertIsNone(self.state_snapshot().observed)
        self.assertEqual(self.state_snapshot().observation_status, 'unconfirmed')
        self.announce(sample(3))
        self.assertEqual(self.state_snapshot().requested, (3200, 3200))
        self.assertTrue(self.state_snapshot().pending)

    def test_missing_malformed_and_wrong_target_clear_only_announced_observations_not_readiness(self):
        for sequence, invalid in enumerate((OSError(errno.ENODATA, 'No sample'), b'800:1600\n', sample(target=DockTarget(17, 24, 'NAGA123'))), 1):
            self.announce(sample(sequence))
            self.assertIsNotNone(self.state_snapshot().observed)
            self.announce(invalid)
            self.assertIsNone(self.state_snapshot().observed)
            with self.state.lock:
                entry, child = self.manager._capture_setting(self.identity)
                self.assertIs(self.manager._ready(entry, child), self.identity)
        self.write(fence=sample(2))
        self.announce(OSError(errno.ENODATA, 'No sample'))
        self.assertEqual(self.state_snapshot().observed, (3200, 3200))

    def test_unknown_child_cannot_be_revived_by_a_dpi_event(self):
        with self.state.lock:
            entry, child = self.manager._capture_setting(self.identity)
            child.available = False
        self.assertIsNone(self.dpi.notify(self.parent))
        self.assertEqual(self.io.calls, [])

    def test_retirement_during_a_passive_read_cannot_publish_into_a_replacement(self):
        entered, release = threading.Event(), threading.Event()

        def read(_payload):
            entered.set()
            self.assertTrue(release.wait(3))
            return sample()
        self.io.up()
        self.io.step('read', 'mouse_dpi_observation', read)
        future = self.dpi.notify(self.parent)
        try:
            self.assertTrue(entered.wait(2))
            detached = self.manager.detach(self.parent)
            self.assertFalse(detached.done())
        finally:
            release.set()
        with self.assertRaises(OSError):
            future.result(3)
        detached.result(3)
        self.join_jobs()
        self.assertEqual(self.manager.settings._observations, {})

    def test_new_intent_arriving_during_a_passive_read_remains_pending(self):
        entered, release = threading.Event(), threading.Event()

        def read(_payload):
            entered.set()
            self.assertTrue(release.wait(3))
            return sample()
        self.io.up()
        self.io.step('read', 'mouse_dpi_observation', read)
        self.io.up()
        future = self.dpi.notify(self.parent)
        try:
            self.assertTrue(entered.wait(2))
            intent = self.manager.settings.request('NAGA123', DockSetting.DPI, (3200, 3200))
        finally:
            release.set()
        future.result(3)
        self.assertIs(self.manager.settings.requested('NAGA123', DockSetting.DPI), intent)
        self.assertTrue(self.state_snapshot().pending)

    def test_retirement_rejects_a_queued_job_before_any_sysfs_io(self):
        with self.state.gate(PARENT + '/slot1'):
            future = self.dpi.notify(self.parent)
            detached = self.manager.detach(self.parent)
        with self.assertRaises(OSError):
            future.result(3)
        detached.result(3)
        self.join_jobs()
        self.assertEqual(self.io.calls, [])
        self.assertEqual(self.dpi._pending, {})

    def test_callback_held_admission_coalesces_a_burst_into_one_passive_followup(self):
        entered, release, reading, read_release = (threading.Event() for _ in range(4))

        def blocked_read(_payload):
            reading.set()
            self.assertTrue(read_release.wait(3))
            return sample(1)
        self.io.up()
        self.io.step('read', 'mouse_dpi_observation', blocked_read)
        self.io.up()
        self.script(sample(2))
        future = self.dpi.notify(self.parent)

        def callback(_future):
            entered.set()
            self.assertTrue(release.wait(3))
        future.add_done_callback(callback)
        try:
            self.assertTrue(reading.wait(2))
            read_release.set()
            self.assertTrue(entered.wait(2))
            for _ in range(1000):
                self.assertIs(self.dpi.notify(self.parent), future)
            self.assertEqual(len(self.dpi._pending), 1)
            self.assertEqual(len(self.io.calls), 3)
        finally:
            read_release.set()
            release.set()
        self.join_jobs()
        self.assertEqual(len(self.io.calls), 6)
        self.assertEqual(self.dpi._pending, {})

    def test_thread_failures_balance_passive_admission_and_ownership(self):
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.dock_lifecycle.threading.' + name, side_effect=RuntimeError('No passive worker')):
                with self.assertRaisesRegex(RuntimeError, 'No passive worker'):
                    self.dpi.notify(self.parent).result(3)
            self.assertEqual(self.dpi._pending, {})
            self.assertEqual(self.state.workers, set())

    def test_global_passive_bound_rejects_without_creating_a_worker(self):
        self.dpi._pending.update({object(): (SimpleNamespace(), False) for _ in range(16)})
        try:
            with self.assertRaises(OSError) as error:
                self.dpi.notify(self.parent).result(3)
            self.assertEqual(error.exception.errno, errno.EBUSY)
            self.assertEqual(self.io.calls, [])
        finally:
            self.dpi._pending.clear()


class DPINotificationOwnershipTest(unittest.TestCase):
    # Reuse the actual opted-in discovery/persistence fixture, not its test cases.
    # pylint: disable=no-member
    manager: DockDiscovery
    epoch: DiscoveryGeneration
    setUp = cohort_harness.DockCohortDiscoveryTest.setUp
    cleanup = cohort_harness.DockCohortDiscoveryTest.cleanup
    block = staticmethod(cohort_harness.DockCohortDiscoveryTest.block)
    verify = cohort_harness.DockCohortDiscoveryTest.verify
    drain_children = cohort_harness.DockCohortDiscoveryTest.drain_children

    def test_missing_versioned_attribute_keeps_settings_without_unversioned_fallback(self):
        self.path.chmod(0o755)
        (self.path / 'mouse_dpi_observation').unlink()
        self.path.chmod(0o555)
        try:
            self.manager.register(self.epoch, **self.kwargs).result(4)
            self.verify()
            entry = self.manager._entries[self.epoch]
            self.assertIsNone(entry.dpi_watcher)
            self.assertIn('NAGA123', self.collection)
        finally:
            self.path.chmod(0o755)
            (self.path / 'mouse_dpi_observation').write_bytes(b'')
            (self.path / 'mouse_dpi_observation').chmod(0o440)
            self.path.chmod(0o555)

    def test_dpi_watcher_constructor_failure_closes_its_owned_descriptor_and_parent(self):
        descriptors = []

        def fail(descriptor, _changed):
            descriptors.append(descriptor)
            raise RuntimeError('No passive DPI watcher')
        with patch('openrazer_daemon.misc.dock_discovery.DockNotifications', fail):
            with self.assertRaisesRegex(RuntimeError, 'No passive DPI watcher'):
                self.manager.register(self.epoch, **self.kwargs).result(4)
        for descriptor in descriptors:
            with self.assertRaises(OSError):
                os.fstat(descriptor)
        self.assertFalse(self.manager.owns(self.epoch))
        self.assertEqual(self.state.claims, {})

    def test_dpi_thread_start_failure_releases_both_watchers_and_registration(self):
        original = threading.Thread.start

        def start(worker):
            if worker.name == 'razer-dock-dpi-notifications':
                raise RuntimeError('No passive DPI thread')
            return original(worker)
        with patch('threading.Thread.start', start):
            with self.assertRaisesRegex(RuntimeError, 'No passive DPI thread'):
                self.manager.register(self.epoch, **self.kwargs).result(4)
        self.assertFalse(self.manager.owns(self.epoch))
        self.assertEqual(self.state.claims, {})

    def test_close_from_passive_watcher_is_rejected_instead_of_self_joining(self):
        from openrazer_daemon.misc.dock_notifications import DockNotifications
        done = threading.Event()
        errors = []
        test = self

        class SelfClosing(DockNotifications):
            def run(self):
                try:
                    test.manager.close()
                except RuntimeError:
                    pass
                else:
                    errors.append('Watcher shutdown did not reject self-join')
                done.set()
                self._stop.wait()
        with patch('openrazer_daemon.misc.dock_discovery.DockNotifications', SelfClosing):
            self.manager.register(self.epoch, **self.kwargs).result(4)
            self.assertTrue(done.wait(2))
        self.assertEqual(errors, [])
