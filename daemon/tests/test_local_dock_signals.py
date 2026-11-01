# SPDX-License-Identifier: GPL-2.0-or-later

import signal
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.misc.local_dock_signals import LocalDockSignals


class LocalDockSignalsTest(unittest.TestCase):
    def setUp(self):
        self.values = {signal.SIGINT: signal.default_int_handler, signal.SIGTERM: signal.SIG_DFL, signal.SIGHUP: signal.SIG_IGN}
        self.before = dict(self.values)
        self.stop = Mock()
        self.owner = LocalDockSignals(self.stop)
        read = patch('signal.getsignal', side_effect=lambda number: self.values[number])
        write = patch('signal.signal', side_effect=lambda number, value: self.values.__setitem__(number, value))
        read.start()
        self.write = write.start()
        self.addCleanup(read.stop)
        self.addCleanup(write.stop)

    def test_native_leases_dispatch_and_restore_exact_default_or_ignored_incumbents(self):
        self.owner.claim()
        for number in self.values:
            self.assertIs(self.values[number], self.owner._handler)
            self.owner._handler(number, None)
        self.assertEqual(self.stop.call_count, 3)
        self.owner.close()
        self.assertEqual(self.values, self.before)

    def test_custom_incumbent_is_never_overwritten(self):
        incumbent = lambda *_: None
        self.values[signal.SIGTERM] = incumbent
        with self.assertRaises(RuntimeError):
            self.owner.claim()
        self.write.assert_not_called()
        self.assertIs(self.values[signal.SIGTERM], incumbent)

    def test_partial_registration_rolls_back_before_any_worker_can_start(self):
        failed = False

        def write(number, value):
            nonlocal failed
            if number == signal.SIGTERM and value is self.owner._handler and not failed:
                failed = True
                raise OSError('Registration failed')
            self.values[number] = value

        self.write.side_effect = write
        with self.assertRaises(OSError):
            self.owner.claim()
        self.assertEqual(self.values, self.before)
        self.assertFalse(self.owner.cleanup_failed)

    def test_failed_restore_reclaims_other_restored_leases_and_marks_uncertainty(self):
        self.owner.claim()

        def write(number, value):
            if number == signal.SIGTERM and value == signal.SIG_DFL:
                raise OSError('Restore failed')
            self.values[number] = value

        self.write.side_effect = write
        with self.assertRaises(OSError):
            self.owner.close()
        self.assertTrue(self.owner.cleanup_failed)
        self.assertTrue(all(value is self.owner._handler for value in self.values.values()))

    def test_foreign_replacement_is_not_restored_over(self):
        self.owner.claim()
        foreign = lambda *_: None
        self.values[signal.SIGINT] = foreign
        with self.assertRaises(RuntimeError):
            self.owner.close()
        self.assertIs(self.values[signal.SIGINT], foreign)

    def test_registration_and_rollback_failure_remains_a_cleanup_failure(self):
        self.write.side_effect = OSError('Native API uncertainty')
        with self.assertRaises(OSError):
            self.owner.claim()
        self.assertTrue(self.owner.cleanup_failed)
        self.assertTrue(self.owner._leases)
