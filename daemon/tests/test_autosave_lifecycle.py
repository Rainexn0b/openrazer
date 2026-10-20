# SPDX-License-Identifier: GPL-2.0-or-later

import threading
import unittest
from unittest.mock import Mock

from openrazer_daemon.misc.autosave_persistence import PersistenceAutoSave


class AutosaveLifecycleTest(unittest.TestCase):
    def test_close_wakes_long_interval_and_joins_worker(self):
        save = Mock()
        manager = PersistenceAutoSave(None, None, {'changed': True}, Mock(), 3600, save)
        manager.thread = threading.Thread(target=manager.watch)
        manager.thread.start()
        manager.close()
        self.assertFalse(manager.thread.is_alive())
        save.assert_not_called()
        manager.close()

    def test_close_before_thread_start_is_safe(self):
        manager = PersistenceAutoSave(None, None, {}, Mock(), 1, Mock())
        manager.thread = threading.Thread(target=manager.watch)
        manager.close()
        self.assertIsNone(manager.thread.ident)
