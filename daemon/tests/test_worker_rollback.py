# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.misc.battery_notifier import BatteryManager
from openrazer_daemon.misc.device_lifecycle import ConstructionResources
from openrazer_daemon.misc.key_event_management import KeyboardKeyManager, KeyWatcher
from openrazer_daemon.misc.ripple_effect import RippleManager


class WorkerRollbackTest(unittest.TestCase):
    def parent(self):
        return SimpleNamespace(_construction_resources=ConstructionResources(), logger=Mock(),
                               getBattery=Mock(), register_observer=Mock(), remove_observer=Mock(), MATRIX_DIMS=(6, 22))

    def test_failed_battery_start_is_owned_before_constructor_returns(self):
        parent = self.parent()
        with patch('openrazer_daemon.misc.battery_notifier.BatteryNotifier.start', side_effect=RuntimeError('start failed')):
            with self.assertRaisesRegex(RuntimeError, 'start failed'):
                BatteryManager(parent, 0, 'fake')
        self.assertTrue(parent._construction_resources.close(parent.logger))
        parent.logger.warning.assert_not_called()

    def test_failed_ripple_start_is_owned_and_removes_observer(self):
        parent = self.parent()
        with patch('openrazer_daemon.misc.ripple_effect.RippleEffectThread.start', side_effect=RuntimeError('start failed')):
            with self.assertRaisesRegex(RuntimeError, 'start failed'):
                RippleManager(parent, 0)
        self.assertTrue(parent._construction_resources.close(parent.logger))
        parent.remove_observer.assert_called_once()
        parent.logger.warning.assert_not_called()

    def test_failed_key_watcher_start_closes_open_input_files(self):
        parent = self.parent()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'fake-input'
            path.touch()
            opened = []
            original = open

            def capture(*args, **kwargs):
                result = original(*args, **kwargs)
                opened.append(result)
                return result
            with patch('openrazer_daemon.misc.key_event_management.open', side_effect=capture):
                with patch.object(KeyWatcher, 'start', side_effect=RuntimeError('start failed')):
                    with self.assertRaisesRegex(RuntimeError, 'start failed'):
                        KeyboardKeyManager(0, [str(path)], parent, testing=True)
            self.assertTrue(parent._construction_resources.close(parent.logger))
            self.assertTrue(opened and all(file.closed for file in opened))
            parent.remove_observer.assert_called_once()

    def test_partial_input_open_failure_closes_previously_opened_file(self):
        first = Mock()
        with patch('openrazer_daemon.misc.key_event_management.open', side_effect=[first, OSError('open failed')]):
            with self.assertRaisesRegex(OSError, 'open failed'):
                KeyWatcher(0, ['one', 'two'], Mock())
        first.close.assert_called_once_with()

    def test_worker_that_does_not_drain_retains_rollback_ownership(self):
        parent = self.parent()
        with patch('openrazer_daemon.misc.battery_notifier.BatteryNotifier') as thread:
            manager = BatteryManager(parent, 0, 'fake')
            thread.return_value.ident = 123
            thread.return_value.is_alive.return_value = True
            self.assertFalse(parent._construction_resources.close(parent.logger))
            self.assertFalse(manager._is_closed)
            self.assertEqual(len(parent._construction_resources.callbacks), 1)
            thread.return_value.is_alive.return_value = False
            self.assertTrue(parent._construction_resources.close(parent.logger))
            self.assertTrue(manager._is_closed)
