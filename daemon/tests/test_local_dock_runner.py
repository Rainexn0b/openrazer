# SPDX-License-Identifier: GPL-2.0-or-later

import signal
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from daemon.tests.local_dock_fakes import Options
from openrazer_daemon.local_dock_runner import LocalDockRunner, main


class StopFakeLoop(BaseException):
    pass


class LocalDockRunnerTest(unittest.TestCase):
    def setUp(self):
        self.values = {signal.SIGINT: signal.default_int_handler, signal.SIGTERM: signal.SIG_DFL, signal.SIGHUP: signal.SIG_DFL}
        self.before = dict(self.values)
        self.stopped = False
        self.callback = None
        self.loop = SimpleNamespace(run=self.run_loop, quit=lambda: setattr(self, 'stopped', True))
        self.process = SimpleNamespace(worker=Mock(), done=threading.Event(), failed=False, quarantined=False,
                                       request_stop=Mock(), join=Mock(), start=self.start_process)
        self.runner = LocalDockRunner(Options(), process_factory=lambda _: self.process)

    def start_process(self):
        self.process.done.set()

    def run_loop(self):
        self.callback()
        if not self.stopped:
            raise StopFakeLoop()  # Test-only disposal of an otherwise retained quarantine.

    def timeout(self, _milliseconds, callback):
        self.callback = callback
        return 42

    def patches(self):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch('signal.getsignal', side_effect=lambda number: self.values[number]))
        self.write = stack.enter_context(patch('signal.signal', side_effect=lambda number, value: self.values.__setitem__(number, value)))
        stack.enter_context(patch('openrazer_daemon.local_dock_runner.GLib.MainLoop', return_value=self.loop))
        stack.enter_context(patch('openrazer_daemon.local_dock_runner.GLib.timeout_add', side_effect=self.timeout))
        stack.enter_context(patch('openrazer_daemon.local_dock_runner.GLib.source_remove', return_value=True))
        return stack

    def test_success_joins_process_before_restoring_native_handlers(self):
        def joined():
            self.assertNotEqual(self.values, self.before)
        self.process.join.side_effect = joined
        with self.patches():
            self.assertEqual(self.runner.run(), 0)
        self.assertEqual(self.values, self.before)
        self.assertTrue(self.runner.closed)

    def test_failed_cleanup_retains_dispatcher_and_signal_leases(self):
        self.process.join.side_effect = RuntimeError('Owned cleanup failed')
        with self.patches(), self.assertLogs('openrazer_daemon.local_dock_runner', level='ERROR'):
            with self.assertRaises(StopFakeLoop):
                self.runner.run()
        self.assertTrue(self.runner.quarantined)
        self.assertFalse(self.runner.closed)
        self.assertNotEqual(self.values, self.before)

    def test_failed_signal_registration_rollback_never_starts_process_or_retries_release(self):
        factory = Mock()
        self.runner.process_factory = factory
        with self.patches(), self.assertLogs('openrazer_daemon.local_dock_runner', level='ERROR'):
            self.write.side_effect = OSError('Uncertain native registration/rollback')
            with self.assertRaises(StopFakeLoop):
                self.runner.run()
            self.assertEqual(self.write.call_count, 2)  # One claim, one rollback; no second release attempt.
        factory.assert_not_called()
        self.assertTrue(self.runner.quarantined)

    def test_custom_incumbent_refusal_is_clean_and_never_allocates_process(self):
        self.values[signal.SIGTERM] = lambda *_: None
        expected = dict(self.values)
        factory = Mock()
        self.runner.process_factory = factory
        with self.patches():
            self.assertEqual(self.runner.run(), 1)
        self.assertEqual(self.values, expected)
        factory.assert_not_called()

    def test_unexpected_loop_exit_cannot_be_taken_as_a_cleanup_certificate(self):
        self.process.start = Mock()
        calls = 0

        def unsolicited():
            nonlocal calls
            calls += 1
            if calls > 1:
                raise StopFakeLoop()
        self.loop.run = unsolicited
        with self.patches(), self.assertLogs('openrazer_daemon.local_dock_runner', level='ERROR'):
            with self.assertRaises(StopFakeLoop):
                self.runner.run()
        self.process.request_stop.assert_called()
        self.assertFalse(self.runner.closed)
        self.assertTrue(self.runner.quarantined)

    def test_cli_requires_all_explicit_flags_before_any_launch(self):
        with patch('openrazer_daemon.local_dock_runner.LocalDockRunner') as runner, \
                patch('sys.stderr'):
            with self.assertRaises(SystemExit) as caught:
                main([])
        self.assertEqual(caught.exception.code, 2)
        runner.assert_not_called()
