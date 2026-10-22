# SPDX-License-Identifier: GPL-2.0-or-later

import errno
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
from openrazer_daemon.misc.dock_settings import DockSettingsStore, SettingIntent
from openrazer_daemon.misc.dock_transport import DockSetting


def identity(generation=1):
    return DeviceIdentity(DeviceRoute('dock/slot1', 'dock', 'DOCK123', 1), 'NAGA123', generation)


class DockSettingsStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dock-store-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'requested.json'
        self.store = DockSettingsStore(self.path)
        self.identity = identity()

    def test_roundtrip_is_requested_only_and_new_registration_starts_unobserved(self):
        intent = self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        self.store.confirm(self.identity, intent)
        self.store.flush()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        restored = DockSettingsStore(self.path)
        restored.load()
        result = restored.snapshot(identity(2), DockSetting.POLL_RATE)
        self.assertEqual(result.requested, (8000,))
        self.assertIsNone(result.observed)
        self.assertTrue(result.pending)
        self.assertTrue(result.requested_persisted)
        self.assertEqual(result.observation_status, 'unknown')
        self.assertEqual(set(json.loads(self.path.read_bytes())), {'schema_version', 'requests'})

    def test_exact_intent_and_registration_ownership_not_equal_looking_tokens(self):
        intent = self.store.request('NAGA123', DockSetting.DPI, (50000, 100))
        clone = SettingIntent(intent.serial, intent.setting, intent.values, intent.revision)
        self.assertFalse(self.store.current(clone))
        with self.assertRaises(OSError):
            self.store.confirm(self.identity, clone)
        self.store.confirm(self.identity, intent)
        self.assertIsNone(self.store.snapshot(identity(), DockSetting.DPI).observed)
        newer = self.store.request('NAGA123', DockSetting.DPI, (800, 800))
        with self.assertRaises(OSError):
            self.store.confirm(self.identity, intent)
        result = self.store.snapshot(self.identity, DockSetting.DPI)
        self.assertEqual(result.requested, newer.values)
        self.assertEqual(result.observed, intent.values)
        self.assertTrue(result.pending)

    def test_reads_never_overwrite_requested_intent_or_ack_visual_state(self):
        intent = self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        self.store.observe(self.identity, DockSetting.POLL_RATE, (1000,))
        self.assertIs(self.store.requested('NAGA123', DockSetting.POLL_RATE), intent)
        self.assertTrue(self.store.snapshot(self.identity, DockSetting.POLL_RATE).pending)
        self.store.confirm(self.identity, intent)
        self.store.observe(self.identity, DockSetting.POLL_RATE, (8000,))
        self.assertFalse(self.store.snapshot(self.identity, DockSetting.POLL_RATE).pending)
        self.store.observe(self.identity, DockSetting.POLL_RATE, (1000,))
        self.assertTrue(self.store.snapshot(self.identity, DockSetting.POLL_RATE).pending)
        effect = self.store.request('NAGA123', DockSetting.LIGHTING, (0, 0))
        self.store.confirm(self.identity, effect)
        self.assertEqual(self.store.snapshot(self.identity, DockSetting.LIGHTING).observation_status, 'acknowledged')
        self.assertIsNone(self.store.snapshot(self.identity, DockSetting.LIGHTING).observed)
        with self.assertRaises(ValueError):
            self.store.observe(self.identity, DockSetting.LIGHTING, (0, 0))
        self.store.invalidate(self.identity)
        self.assertTrue(self.store.snapshot(self.identity, DockSetting.LIGHTING).pending)

    def test_failed_atomic_replace_preserves_old_file_and_cleans_owned_temporary(self):
        self.store.request('NAGA123', DockSetting.POLL_RATE, (1000,))
        self.store.flush()
        before = self.path.read_bytes()
        self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        with patch('openrazer_daemon.misc.dock_settings.os.replace', side_effect=OSError(errno.ENOSPC, 'No space')):
            with self.assertRaises(OSError):
                self.store.flush()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertFalse(self.store.snapshot(self.identity, DockSetting.POLL_RATE).requested_persisted)
        self.store.flush()
        self.assertEqual(json.loads(self.path.read_bytes())['requests'][0]['values'], [8000])

    def test_fd_wrapper_failure_closes_descriptor_and_unlinks_owned_temporary(self):
        self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        descriptors = []
        original_close = os.close

        def closed(descriptor):
            descriptors.append(descriptor)
            return original_close(descriptor)
        with patch('openrazer_daemon.misc.dock_settings.os.fdopen', side_effect=OSError(errno.ENOMEM, 'No wrapper')), \
                patch('openrazer_daemon.misc.dock_settings.os.close', side_effect=closed):
            with self.assertRaises(OSError):
                self.store.flush()
        self.assertEqual(len(descriptors), 1)
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_short_file_write_cannot_replace_valid_intent_with_truncated_data(self):
        self.store.request('NAGA123', DockSetting.POLL_RATE, (1000,))
        self.store.flush()
        before = self.path.read_bytes()
        self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        original = os.fdopen

        class ShortStream:
            def __init__(self, *args):
                self.stream = original(*args)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def write(self, payload):
                return self.stream.write(payload[:-1])
        with patch('openrazer_daemon.misc.dock_settings.os.fdopen', side_effect=ShortStream):
            with self.assertRaises(OSError) as raised:
                self.store.flush()
        self.assertEqual(raised.exception.errno, errno.EIO)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_file_and_request_bounds_reject_overflow_without_truncating_intent(self):
        for number in range(512):
            self.store.request('A' * 18 + f'{number:04d}', DockSetting.DPI_STAGES, (5, 5) + (50000, 50000) * 5)
        with self.assertRaises(ValueError):
            self.store.request('ONEEXTRA', DockSetting.POLL_RATE, (8000,))
        with self.assertRaises(ValueError):
            self.store.flush()
        self.assertFalse(self.path.exists())
        self.assertEqual(len(self.store._intents), 512)

    def test_new_request_during_flush_is_not_declared_persisted_by_older_snapshot(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        original = os.replace

        def blocked(source, destination):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
            return original(source, destination)

        def flush():
            try:
                self.store.flush()
            except BaseException as error:
                errors.append(error)
        self.store.request('NAGA123', DockSetting.POLL_RATE, (1000,))
        with patch('openrazer_daemon.misc.dock_settings.os.replace', side_effect=blocked):
            worker = threading.Thread(target=flush)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertFalse(self.store.snapshot(self.identity, DockSetting.POLL_RATE).requested_persisted)
        self.store.flush()
        self.assertEqual(json.loads(self.path.read_bytes())['requests'][0]['values'], [8000])

    def test_strict_load_rejects_malformed_and_coerced_files_without_partial_intent(self):
        entry = {'serial': 'NAGA123', 'setting': 'mouse_poll_rate', 'values': [8000]}
        invalid = [b'{}', b'{"schema_version":1,"schema_version":1,"requests":[]}', b'X' * 65537]
        for document in ({'schema_version': True, 'requests': []}, {'schema_version': 2, 'requests': []},
                         {'schema_version': 1, 'requests': [entry, entry]}, {'schema_version': 1, 'requests': [entry], 'observed': 8000}):
            invalid.append(json.dumps(document).encode())
        for key, values in (('serial', ('', 'bad_serial')), ('setting', ('arbitrary_command',)),
                            ('values', ([True], ['8000'], [8000.0], [250], [8000, 0]))):
            for value in values:
                invalid.append(json.dumps({'schema_version': 1, 'requests': [entry, {**entry, key: value}]}).encode())
        for payload in invalid:
            with self.subTest(payload=payload[:120]):
                self.path.write_bytes(payload)
                store = DockSettingsStore(self.path)
                with self.assertRaises(ValueError):
                    store.load()
                self.assertIsNone(store.requested('NAGA123', DockSetting.POLL_RATE))

    def test_loading_cannot_overwrite_live_application_intent(self):
        other = DockSettingsStore(self.path)
        other.request('NAGA123', DockSetting.POLL_RATE, (1000,))
        other.flush()
        intent = self.store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        with self.assertRaises(OSError) as raised:
            self.store.load()
        self.assertEqual(raised.exception.errno, errno.EBUSY)
        self.assertIs(self.store.requested('NAGA123', DockSetting.POLL_RATE), intent)

    def test_memory_store_and_constructor_never_claim_durable_or_observed_state(self):
        with patch.object(Path, 'open', side_effect=AssertionError('Unexpected I/O')):
            store = DockSettingsStore()
            store.request('NAGA123', DockSetting.POLL_RATE, (8000,))
            store.flush()
            store.load()
        self.assertFalse(store.snapshot(self.identity, DockSetting.POLL_RATE).requested_persisted)
        self.assertTrue(store.snapshot(self.identity, DockSetting.POLL_RATE).pending)
        with self.assertRaises(AttributeError):
            store.path = self.path
