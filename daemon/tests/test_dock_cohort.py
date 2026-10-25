# SPDX-License-Identifier: GPL-2.0-or-later

"""Candidate file isolation/lifetime and intent-only load; owned temporary files."""

import errno
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from daemon.tests import test_dock_candidate as candidate_harness
from daemon.tests import test_dock_discovery as discovery_harness
from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.dbus_services.dock_settings import DockNagaSettingsService
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, DiscoveryGeneration
from openrazer_daemon.misc.dock_candidate import CandidateDockRegistration, CandidateMouseDockPro
from openrazer_daemon.misc.dock_cohort import DockSettingsCohort
from openrazer_daemon.misc.dock_discovery import DockDiscovery
from openrazer_daemon.misc.dock_transport import DockSetting


class DockCohortTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dock-cohort-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / 'intent.json'
        self.state = DeviceLifecycle()
        self.owners = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for owner in self.owners:
            owner.close()
        self.assertEqual(self.state.workers, set())

    def owner(self, **kwargs):
        owner = DockSettingsCohort(self.state, str(self.path), **kwargs)
        self.owners.append(owner)
        return owner

    def initial(self):
        payload = {'schema_version': 1, 'requests': [{'serial': 'NAGA123', 'setting': 'mouse_poll_rate', 'values': [8000]}]}
        self.path.write_text(json.dumps(payload))
        self.path.chmod(0o600)
        return self.path.read_bytes()

    def test_allocation_is_io_free_and_requires_explicit_absolute_path(self):
        with patch('os.open', side_effect=AssertionError('Constructor I/O')):
            self.owner()
            for path in (None, '', 'relative.json', 1):
                with self.assertRaises(ValueError):
                    DockSettingsCohort(self.state, path)
        self.assertFalse(self.path.exists())

    def test_owned_load_is_intent_only_and_never_creates_a_missing_file(self):
        owner = self.owner()
        store = owner.start().result(3)
        self.assertIs(store, owner.store)
        self.assertTrue(owner.loaded)
        self.assertFalse(self.path.exists())
        store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        store.flush()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        document = json.loads(self.path.read_text())
        self.assertEqual(set(document), {'schema_version', 'requests'})
        owner.close()
        newer = self.owner()
        newer.start().result(3)
        snapshot = newer.store.snapshot(SimpleNamespace(serial='NAGA123'), DockSetting.POLL_RATE)
        self.assertEqual(snapshot.requested, (8000,))
        self.assertTrue(snapshot.requested_persisted)
        self.assertTrue(snapshot.pending)
        self.assertIsNone(snapshot.observed)
        self.assertEqual(snapshot.observation_status, 'unknown')

    def test_load_is_on_an_owned_worker_without_collection_lock(self):
        self.initial()
        original = DockSettingsCohort.read_payload
        visits = []

        def read(owner):
            self.assertFalse(self.state.lock._is_owned())
            self.assertIn(threading.current_thread(), self.state.workers)
            self.assertNotEqual(threading.current_thread(), threading.main_thread())
            visits.append(True)
            return original(owner)
        with patch.object(DockSettingsCohort, 'read_payload', read):
            self.owner().start().result(3)
        self.assertEqual(visits, [True])

    def test_second_owner_fails_closed_without_releasing_first_lock(self):
        first, second = self.owner(), self.owner()
        first.start().result(3)
        with self.assertRaises(OSError):
            second.start().result(3)
        second.close()
        first.store.request('NAGA123', DockSetting.DPI, (1600, 3200))
        first.store.flush()
        self.assertTrue(self.path.exists())

    def test_malformed_file_is_not_overwritten_and_never_becomes_ready(self):
        self.path.write_bytes(b'legacy-or-malformed')
        self.path.chmod(0o600)
        owner = self.owner()
        with self.assertRaises(ValueError):
            owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        with self.assertRaises(OSError):
            owner.store.flush()
        self.assertFalse(owner.loaded)
        self.assertEqual(self.path.read_bytes(), b'legacy-or-malformed')

    def test_symlinks_hardlinks_and_nonprivate_files_are_rejected(self):
        original = self.initial()
        target = self.root / 'foreign'
        self.path.rename(target)
        for kind in ('symlink', 'hardlink', 'nonprivate'):
            if kind == 'symlink':
                self.path.symlink_to(target)
            elif kind == 'hardlink':
                os.link(target, self.path)
            else:
                self.path.write_bytes(original)
                self.path.chmod(0o644)
            owner = self.owner()
            with self.assertRaises(OSError):
                owner.start().result(3)
            owner.close()
            self.path.unlink()
            self.assertEqual(target.read_bytes(), original)

    def test_missing_or_shared_directory_is_never_created_or_relaxed(self):
        missing = self.root / 'missing' / 'intent.json'
        owner = DockSettingsCohort(self.state, str(missing))
        self.owners.append(owner)
        with self.assertRaises(FileNotFoundError):
            owner.start().result(3)
        self.assertFalse(missing.parent.exists())
        self.root.chmod(0o755)
        owner = self.owner()
        with self.assertRaises(PermissionError):
            owner.start().result(3)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o755)

    def test_legacy_alias_is_rejected_without_opening_or_changing_it(self):
        before = self.initial()
        owner = self.owner(forbidden_paths=(str(self.path),))
        with self.assertRaises(ValueError):
            owner.start().result(3)
        self.assertEqual(self.path.read_bytes(), before)

    def test_external_file_change_does_not_get_overwritten_by_pending_intent(self):
        self.initial()
        owner = self.owner()
        owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (4000,))
        self.path.write_bytes(b'external user work')
        with self.assertRaises(OSError) as raised:
            owner.store.flush()
        self.assertEqual(raised.exception.errno, errno.ESTALE)
        self.assertEqual(self.path.read_bytes(), b'external user work')
        self.assertFalse(owner.store.snapshot(SimpleNamespace(serial='NAGA123'), DockSetting.POLL_RATE).requested_persisted)

    def test_loaded_intent_checks_ownership_even_without_new_revision(self):
        self.initial()
        owner = self.owner()
        owner.start().result(3)
        identity = SimpleNamespace(serial='NAGA123')
        self.assertTrue(owner.store.snapshot(identity, DockSetting.POLL_RATE).requested_persisted)
        self.path.write_bytes(b'external user work')
        with self.assertRaises(OSError):
            owner.store.flush()
        self.assertFalse(owner.store.snapshot(identity, DockSetting.POLL_RATE).requested_persisted)
        self.assertEqual(self.path.read_bytes(), b'external user work')

    def test_replaced_directory_and_lock_cannot_redirect_old_owner(self):
        owner = self.owner()
        owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        lock = self.root / '.intent.json.lock'
        lock.rename(self.root / 'old-lock')
        lock.write_bytes(b'')
        lock.chmod(0o600)
        with self.assertRaises(OSError):
            owner.store.flush()
        self.assertFalse(self.path.exists())
        retired = self.root.with_name(self.root.name + '-retired')
        self.root.rename(retired)
        self.root.mkdir(mode=0o700)
        try:
            with self.assertRaises(OSError):
                owner.store.flush()
            self.assertFalse(self.path.exists())
        finally:
            self.root.rmdir()
            retired.rename(self.root)

    def test_directory_sync_failure_is_not_durable_and_explicit_retry_is_required(self):
        owner = self.owner()
        owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        original = os.fsync

        def sync(descriptor):
            if descriptor == owner._directory:
                raise OSError(errno.EIO, 'Directory sync failed')
            return original(descriptor)
        with patch('os.fsync', sync):
            with self.assertRaises(OSError):
                owner.store.flush()
        self.assertFalse(owner.store.snapshot(SimpleNamespace(serial='NAGA123'), DockSetting.POLL_RATE).requested_persisted)
        owner.store.flush()
        self.assertTrue(owner.store.snapshot(SimpleNamespace(serial='NAGA123'), DockSetting.POLL_RATE).requested_persisted)
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith('.intent.json.')], ['.intent.json.lock'])

    def test_thread_failures_and_cancelled_start_balance_ownership(self):
        for name in ('Thread', 'Thread.start'):
            owner = self.owner()
            with patch('openrazer_daemon.misc.dock_cohort.threading.' + name, side_effect=RuntimeError('No load worker')):
                with self.assertRaisesRegex(RuntimeError, 'No load worker'):
                    owner.start().result(3)
            self.assertEqual(self.state.workers, set())
        owner = self.owner()
        owner.retire()
        with patch('os.open', side_effect=AssertionError('Cancelled load I/O')):
            with self.assertRaises(OSError):
                owner.start().result(3)

    def test_private_settings_activation_requires_docks_and_explicit_path(self):
        for kwargs in ({'_candidate_dock_settings': True}, {'_candidate_docks': True, '_candidate_dock_settings': True},
                       {'_candidate_dock_intent_path': str(self.path)}, {'_candidate_dock_settings': 1}):
            with self.assertRaises(ValueError):
                RazerDaemon(**kwargs)

    def test_foreign_replacement_after_atomic_replace_is_never_adopted_as_our_file(self):
        owner = self.owner()
        owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        original = os.replace

        def replace(*args, **kwargs):
            original(*args, **kwargs)
            foreign = self.root / 'foreign'
            foreign.write_bytes(b'external user work')
            foreign.chmod(0o600)
            original(foreign, self.path)
        with patch('os.replace', replace):
            with self.assertRaises(OSError):
                owner.store.flush()
        self.assertEqual(self.path.read_bytes(), b'external user work')
        with self.assertRaises(OSError):
            owner.store.flush()
        self.assertEqual(self.path.read_bytes(), b'external user work')

    def test_directory_permission_change_fails_closed_before_temporary_creation(self):
        owner = self.owner()
        owner.start().result(3)
        owner.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        self.root.chmod(0o755)
        with self.assertRaises(OSError):
            owner.store.flush()
        self.assertFalse(self.path.exists())

    def test_retirement_during_load_does_not_publish_readiness_or_restore(self):
        before = self.initial()
        entered, release = threading.Event(), threading.Event()
        original = DockSettingsCohort.read_payload

        def read(owner):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing load release')
            return original(owner)
        owner = self.owner()
        with patch.object(DockSettingsCohort, 'read_payload', read):
            future = owner.start()
            try:
                self.assertTrue(entered.wait(2))
                with self.state.lock:
                    owner.retire()
                self.assertFalse(future.done())
            finally:
                release.set()
            with self.assertRaises(OSError):
                future.result(3)
        self.assertFalse(owner.loaded)
        self.assertEqual(self.path.read_bytes(), before)


class DockCohortDiscoveryTest(unittest.TestCase):
    # Attributes are supplied by the unchanged discovery/candidate fixture setup.
    # pylint: disable=no-member
    manager: DockDiscovery
    epoch: DiscoveryGeneration
    block = staticmethod(discovery_harness.DockDiscoveryTest.block)
    verify = discovery_harness.DockDiscoveryTest.verify
    drain_children = discovery_harness.DockDiscoveryTest.drain_children

    def setUp(self):
        discovery_harness.DockDiscoveryTest.setUp(self)
        self.assertTrue(self.manager.close())
        self.intent_path = self.path.parent / 'candidate-intent.json'
        self.intent_path.write_text('{"schema_version":1,"requests":[]}')
        self.intent_path.chmod(0o600)
        self.cohort = DockSettingsCohort(self.state, str(self.intent_path))
        self.manager = DockDiscovery(self.state, self.collection, logger=self.manager.logger,
                                     watcher_factory=discovery_harness.QuietNotifications, settings_cohort=self.cohort)
        self.expected_close = True

    def cleanup(self):
        self.assertEqual(self.manager.close(), self.expected_close)
        candidate_harness.DockCandidateTest.cleanup(self)

    def test_blocked_load_prevents_parent_io_and_settings_publication(self):
        entered, release = threading.Event(), threading.Event()
        original = self.cohort.read_payload

        def read():
            self.assertFalse(self.state.lock._is_owned())
            self.block(entered, release)
            return original()
        with patch.object(self.cohort, 'read_payload', read), patch.object(CandidateDockRegistration, 'execute', autospec=True, side_effect=CandidateDockRegistration.execute) as execute:
            future = self.manager.register(self.epoch, **self.kwargs)
            try:
                self.assertTrue(entered.wait(2))
                execute.assert_not_called()
                self.assertEqual(self.collection.serials(), [])
                self.assertEqual(self.state.claims, {})
                self.assertFalse(self.cohort.loaded)
            finally:
                release.set()
            future.result(4)
        self.verify()
        self.assertIsInstance(self.collection['NAGA123'].dbus, DockNagaSettingsService)

    def test_failed_load_never_falls_back_or_retries_even_for_a_fresh_parent_epoch(self):
        self.intent_path.write_bytes(b'malformed candidate state')
        self.expected_close = False
        with patch.object(self.cohort, 'read_payload', wraps=self.cohort.read_payload) as read, patch.object(CandidateDockRegistration, 'execute', side_effect=AssertionError('Parent I/O before load')):
            with self.assertRaises(ValueError):
                self.manager.register(self.epoch, **self.kwargs).result(4)
            self.intent_path.write_text('{"schema_version":1,"requests":[]}')
            self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            with self.assertRaises(ValueError):
                self.manager.register(self.epoch, **self.kwargs).result(4)
            self.assertEqual(read.call_count, 1)
        self.assertFalse(self.cohort.loaded)
        self.assertEqual(self.collection.serials(), [])
        self.assertEqual(self.state.claims, {})

    def test_parent_detach_during_load_never_constructs_or_publishes_a_device(self):
        entered, release = threading.Event(), threading.Event()
        original = self.cohort.read_payload

        def read():
            self.block(entered, release)
            return original()
        with patch.object(self.cohort, 'read_payload', read), patch.object(CandidateMouseDockPro, '__init__', side_effect=AssertionError('Retired parent construction')):
            future = self.manager.register(self.epoch, **self.kwargs)
            try:
                self.assertTrue(entered.wait(2))
                detached = self.manager.detach(self.epoch)
                self.assertFalse(detached.done())
                self.assertEqual(self.collection.serials(), [])
            finally:
                release.set()
            with self.assertRaises(OSError):
                future.result(4)
            detached.result(4)

    def test_shutdown_fences_blocked_load_without_parent_io_or_publication(self):
        entered, release = threading.Event(), threading.Event()
        original = self.cohort.read_payload

        def read():
            self.block(entered, release)
            return original()
        self.expected_close = False
        with patch.object(self.cohort, 'read_payload', read), patch.object(CandidateDockRegistration, 'execute', side_effect=AssertionError('Cancelled parent I/O')):
            future = self.manager.register(self.epoch, **self.kwargs)
            try:
                self.assertTrue(entered.wait(2))
                with self.state.lock:
                    self.manager.begin_close()
                self.assertFalse(future.done())
                self.assertEqual(self.collection.serials(), [])
            finally:
                release.set()
            with self.assertRaises(OSError):
                future.result(4)
        self.assertFalse(self.cohort.loaded)
