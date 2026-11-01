# SPDX-License-Identifier: GPL-2.0-or-later

import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests.local_dock_fakes import gate, wait
from openrazer_daemon.misc.local_dock_monitor import LocalDockMonitor


class LocalDockMonitorTest(unittest.TestCase):
    def setUp(self):
        self.changed, self.failed = Mock(), Mock()
        self.owner = LocalDockMonitor(self.changed, self.failed)
        self.context, self.monitor = Mock(), Mock()

    def open(self):
        with patch('openrazer_daemon.misc.local_dock_monitor.Context', return_value=self.context), \
                patch('openrazer_daemon.misc.local_dock_monitor.Monitor') as factory:
            factory.from_netlink.return_value = self.monitor
            self.owner.open()

    def test_inert_until_open_and_enables_hid_queue_before_inventory(self):
        self.assertIsNone(self.owner.context)
        self.open()
        self.monitor.filter_by.assert_called_once_with(subsystem='hid')
        self.monitor.start.assert_called_once_with()
        self.owner.close()
        self.assertIsNone(self.owner.monitor)
        self.assertIsNone(self.owner.context)
        self.monitor.close.assert_not_called()

    def test_partial_monitor_acquisition_retains_context_until_explicit_cleanup(self):
        with patch('openrazer_daemon.misc.local_dock_monitor.Context', return_value=self.context), \
                patch('openrazer_daemon.misc.local_dock_monitor.Monitor.from_netlink', side_effect=OSError('fail')):
            with self.assertRaises(OSError):
                self.owner.open()
        self.assertIs(self.owner.context, self.context)
        self.owner.close()
        self.assertIsNone(self.owner.context)

    def test_close_drains_poll_and_fences_late_event(self):
        self.open()
        barrier = gate()

        def poll(**_kwargs):
            barrier.entered.set()
            if not barrier.release.wait(3):
                raise RuntimeError('Missing fake release')
            return object()

        self.monitor.poll.side_effect = poll
        self.owner.start()
        wait(self, barrier.entered)
        closed = threading.Event()
        worker = threading.Thread(target=lambda: (self.owner.close(), closed.set()))
        worker.start()
        try:
            wait(self, self.owner._stop)
            self.assertFalse(closed.is_set())
        finally:
            barrier.release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.owner.worker.is_alive())
        self.changed.assert_not_called()

    def test_thread_start_failure_is_owned_without_a_borrowed_fd_close(self):
        self.open()
        with patch('threading.Thread') as worker:
            worker.return_value.start.side_effect = RuntimeError('fail')
            worker.return_value.ident = None
            with self.assertRaises(RuntimeError):
                self.owner.start()
            with self.assertRaises(RuntimeError):
                self.owner.close()
            self.assertIs(self.owner.monitor, self.monitor)
            worker.return_value.join.assert_not_called()
        self.monitor.close.assert_not_called()

    def test_poll_failure_requests_process_stop_without_thread_exception(self):
        self.open()
        self.monitor.poll.side_effect = OSError('Lost monitor')
        event = threading.Event()
        self.failed.side_effect = event.set
        self.owner.start()
        wait(self, event)
        self.owner.close()
        self.failed.assert_called_once_with()
        self.changed.assert_not_called()
