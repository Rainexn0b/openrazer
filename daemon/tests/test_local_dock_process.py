# SPDX-License-Identifier: GPL-2.0-or-later

import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests.local_dock_fakes import Daemon, Options, Publication, gate, wait, wait_done
from openrazer_daemon.misc.local_dock_process import LocalDockProcess


class LocalDockProcessTest(unittest.TestCase):
    def owner(self, **kwargs):
        return LocalDockProcess(Options(), publication_factory=kwargs.get('publication_factory', Publication),
                                daemon_factory=kwargs.get('daemon_factory', Daemon))

    def test_inert_allocation_then_name_before_initialization_and_close_before_bus(self):
        owner = self.owner()
        self.assertIsNone(owner.worker)
        owner.start()
        wait(self, owner.ready)
        owner.request_stop()
        wait_done(self, owner)
        owner.join()
        self.assertFalse(owner.failed)
        self.assertEqual(owner.publication.trace, ['acquire', 'initialize', 'daemon-close', 'bus-close'])
        with self.assertRaises(RuntimeError):
            owner.start()

    def test_stop_before_start_never_acquires_bus_or_constructs_daemon(self):
        publication, daemon = Mock(), Mock()
        owner = self.owner(publication_factory=publication, daemon_factory=daemon)
        owner.request_stop()
        owner.start()
        wait_done(self, owner)
        owner.join()
        publication.assert_not_called()
        daemon.assert_not_called()

    def test_failed_admission_closes_only_its_raw_bus_and_never_allocates_daemon(self):
        class Failed(Publication):
            def acquire(self):
                super().acquire()
                raise RuntimeError('Incumbent')

        daemon = Mock()
        owner = self.owner(publication_factory=Failed, daemon_factory=daemon)
        owner.start()
        wait_done(self, owner)
        owner.join()
        self.assertTrue(owner.failed)
        self.assertTrue(owner.publication.closed)
        daemon.assert_not_called()

    def test_stop_during_bus_acquisition_retains_and_joins_late_native_owner(self):
        barrier = gate()

        class Blocked(Publication):
            def acquire(self):
                barrier.entered.set()
                if not barrier.release.wait(3):
                    raise RuntimeError('Missing fake release')
                super().acquire()

        daemon = Mock()
        owner = self.owner(publication_factory=Blocked, daemon_factory=daemon)
        owner.start()
        try:
            wait(self, barrier.entered)
            owner.request_stop()
            self.assertTrue(owner.publication.retired)
            self.assertFalse(owner.publication.closed)
            self.assertFalse(owner.done.is_set())
        finally:
            barrier.release.set()
            wait_done(self, owner)
        owner.join()
        daemon.assert_not_called()
        self.assertTrue(owner.publication.closed)

    def test_stop_during_initialization_fences_immediately_and_waits_before_bus_release(self):
        barrier = gate()

        class Blocked(Daemon):
            def initialize(self):
                barrier.entered.set()
                if not barrier.release.wait(3):
                    raise RuntimeError('Missing fake release')
                super().initialize()

        owner = self.owner(daemon_factory=Blocked)
        owner.start()
        try:
            wait(self, barrier.entered)
            owner.request_stop()
            self.assertTrue(owner.daemon.retired)
            self.assertFalse(owner.daemon.closed)
            self.assertFalse(owner.publication.closed)
        finally:
            barrier.release.set()
            wait_done(self, owner)
        owner.join()
        self.assertFalse(owner.ready.is_set())
        self.assertTrue(owner.daemon.closed)

    def test_partial_initialization_failure_uses_exact_allocated_daemon_cleanup(self):
        class Failed(Daemon):
            def initialize(self):
                super().initialize()
                raise ValueError('Partial startup')

        owner = self.owner(daemon_factory=Failed)
        owner.start()
        wait_done(self, owner)
        owner.join()
        self.assertTrue(owner.failed)
        self.assertEqual(owner.publication.trace, ['acquire', 'initialize', 'daemon-close', 'bus-close'])

    def test_blocked_cleanup_retains_bus_through_repeated_stop(self):
        barrier = gate()

        class Blocked(Daemon):
            def close(self):
                barrier.entered.set()
                if not barrier.release.wait(3):
                    raise RuntimeError('Missing fake release')
                super().close()

        owner = self.owner(daemon_factory=Blocked)
        owner.start()
        wait(self, owner.ready)
        owner.request_stop()
        try:
            wait(self, barrier.entered)
            for _ in range(3):
                owner.request_stop()
            self.assertFalse(owner.publication.closed)
            self.assertFalse(owner.done.is_set())
        finally:
            barrier.release.set()
            wait_done(self, owner)
        owner.join()
        self.assertTrue(owner.publication.closed)

    def test_failed_cleanup_quarantines_without_bus_close_or_retry(self):
        class Failed(Daemon):
            def close(self):
                self.publication.trace.append('failed-close')
                raise OSError('Cleanup failed')

        owner = self.owner(daemon_factory=Failed)
        owner.start()
        wait(self, owner.ready)
        owner.request_stop()
        wait_done(self, owner)
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                owner.join()
            owner.request_stop()
        self.assertTrue(owner.quarantined)
        self.assertFalse(owner.publication.closed)
        self.assertEqual(owner.publication.trace, ['acquire', 'initialize', 'failed-close'])

    def test_failed_fence_or_native_close_never_becomes_clean_success(self):
        class FailedFence(Daemon):
            def begin_close(self):
                raise OSError('Fence failed')

        class FailedBus(Publication):
            def close(self):
                raise OSError('Disconnect failed')

        for kwargs in ({'daemon_factory': FailedFence}, {'publication_factory': FailedBus}):
            with self.subTest(kwargs=kwargs):
                owner = self.owner(**kwargs)
                owner.start()
                wait(self, owner.ready)
                owner.request_stop()
                wait_done(self, owner)
                with self.assertRaises(RuntimeError):
                    owner.join()
                self.assertTrue(owner.quarantined)

    def test_worker_start_failure_never_acquires_external_resources(self):
        owner = self.owner()
        with patch('threading.Thread') as worker:
            worker.return_value.start.side_effect = RuntimeError('Start failed')
            with self.assertRaises(RuntimeError):
                owner.start()
        self.assertTrue(owner.failed)
        self.assertTrue(owner.done.is_set())
        self.assertIsNone(owner.publication)
        self.assertTrue(owner.quarantined)

    def test_native_start_that_raises_after_acceptance_cannot_release_late_owner(self):
        native_thread = threading.Thread
        barrier = gate()

        class Blocked(Daemon):
            def initialize(self):
                barrier.entered.set()
                if not barrier.release.wait(3):
                    raise RuntimeError('Missing fake release')

        class UncertainThread:
            def __init__(self, **kwargs):
                self.native = native_thread(**kwargs)

            def start(self):
                self.native.start()
                if not barrier.entered.wait(3):
                    raise RuntimeError('Missing native acceptance')
                raise RuntimeError('Start raised after native acceptance')

            @property
            def ident(self):
                return self.native.ident

            def join(self, *args):
                self.native.join(*args)

        owner = self.owner(daemon_factory=Blocked)
        with patch('threading.Thread', UncertainThread):
            try:
                with self.assertRaises(RuntimeError):
                    owner.start()
                with self.assertRaises(RuntimeError):
                    owner.join()  # Must not block the dispatcher on uncertain native ownership.
                self.assertFalse(owner.publication.closed)
            finally:
                barrier.release.set()
                owner.worker.join(3)
        self.assertTrue(owner.quarantined)
        self.assertFalse(owner.publication.closed)
