# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from daemon.tests.dock_pairing_registration_fakes import Publication
from daemon.tests.local_pairing_fakes import PairingMonitor, options
from openrazer_daemon.misc.local_pairing_daemon import LocalPairingDaemon
from openrazer_daemon.misc.local_pairing_config import LocalPairingOptions
from openrazer_daemon.misc.local_pairing_monitor import LocalPairingMonitor


class LocalPairingDaemonTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='local-pairing-')
        self.addCleanup(temporary.cleanup)
        self.trace = []
        self.monitor = PairingMonitor(temporary.name, self.trace)
        self.publication = Publication(self, SimpleNamespace(lock=Mock(_is_owned=lambda: False)))
        self.stopped = Mock()
        self.daemon = LocalPairingDaemon(options(temporary.name), self.publication, self.stopped, monitor_factory=self.monitor.factory)
        self.addCleanup(self.daemon.close)

    def test_allocation_does_not_create_context_or_bus_or_enumerate(self):
        self.assertEqual(self.trace, [])
        self.assertEqual(self.monitor.inventory.calls, [])
        self.assertEqual(self.publication.exports, {})
        self.assertIsNone(self.daemon.registration)

    def test_source_embedding_starts_monitor_before_inventory_and_never_settings_startup(self):
        listing = self.monitor.inventory.list_devices

        def inventory(**filters):
            self.assertEqual(self.trace[:2], ['monitor-open', 'monitor-start'])
            return listing(**filters)

        self.monitor.context.list_devices = inventory
        with patch('openrazer_daemon.misc.local_dock_daemon.LocalDockDaemon.__init__', side_effect=AssertionError('Settings startup')):
            self.daemon.initialize()
        self.assertEqual(len(self.daemon.collection), 1)
        self.assertEqual(len(self.publication.exports), 2)
        self.assertEqual(self.daemon.registration.owner.snapshot().phase, 'uninitialized')
        self.assertFalse(hasattr(self.daemon, '_candidate_dock_discovery'))
        self.assertFalse(hasattr(self.daemon, '_cohort'))
        callbacks, values = queue.Queue(), []
        self.daemon.replies.idle_add = callbacks.put
        self.daemon.getDevices(reply=values.append, failure=lambda _: self.fail('Discovery failed'))
        callbacks.get(timeout=2)()
        self.assertEqual(values, [['DOCK123']])

    def test_any_physical_usb_hid_change_retires_without_rescan_or_restore(self):
        self.daemon.initialize()
        calls = list(self.monitor.inventory.calls)
        self.monitor.changed(SimpleNamespace(subsystem='input'))
        self.assertTrue(self.daemon._current())
        self.monitor.changed(SimpleNamespace(subsystem='usb'))
        self.assertFalse(self.daemon._current())
        self.assertFalse(self.daemon.registration.current())
        self.assertTrue(self.monitor.retired)
        self.stopped.assert_called_once()
        self.assertEqual(self.monitor.inventory.calls, calls)

    def test_monitor_failure_and_stop_before_initialization_do_no_inventory(self):
        self.daemon.begin_close()
        with self.assertRaises(OSError):
            self.daemon.initialize()
        self.assertEqual(self.monitor.inventory.calls, [])
        self.daemon._monitor_failed()
        self.assertTrue(self.daemon.failed)

    def test_disabled_legacy_policy_is_mandatory_before_monitor_or_device_io(self):
        Path(self.daemon.options.config_path).write_text('[Startup]\nrestore_persistence = true\n')
        with self.assertRaises(ValueError):
            self.daemon.initialize()
        self.assertEqual(self.trace, [])
        self.assertEqual(self.monitor.inventory.calls, [])

    def test_query_free_close_releases_device_then_root_and_is_idempotent(self):
        self.daemon.initialize()
        with patch('os.open', side_effect=AssertionError('Cleanup query')), patch.object(self.monitor.context, 'list_devices', side_effect=AssertionError('Cleanup enumeration')):
            self.daemon.close()
            self.daemon.close()
        self.assertEqual(self.publication.exports, {})
        self.assertEqual(self.trace, ['monitor-open', 'monitor-start', 'monitor-close'])


class LocalPairingOptionsTest(unittest.TestCase):
    def test_explicit_pairing_flags_root_address_and_group_policy(self):
        for candidate, pairing in ((False, True), (True, False), (1, True), (True, 1)):
            with self.assertRaises(ValueError):
                LocalPairingOptions('unix:path=/fake', '/fake/config', 'fake', candidate, pairing).preflight()
        options_value = LocalPairingOptions('unix:path=/fake', '/fake/config', 'fake', True, True)
        with patch('os.getuid', return_value=0), self.assertRaises(ValueError):
            options_value.preflight()
        with patch('os.getuid', return_value=1000), patch('os.geteuid', return_value=1000), patch('os.getgid', return_value=1000), patch('os.getegid', return_value=1000):
            with patch.dict('os.environ', {'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/other'}), self.assertRaises(ValueError):
                options_value.preflight()
            with patch.dict('os.environ', {'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/fake'}), patch('grp.getgrnam', return_value=SimpleNamespace(gr_gid=1000)):
                options_value.preflight()


class LocalPairingMonitorTest(unittest.TestCase):
    def test_both_physical_subsystems_queue_before_worker_start_and_no_borrowed_fd_close(self):
        context, native = Mock(), Mock()
        with patch('openrazer_daemon.misc.local_pairing_monitor.Context', return_value=context) as create, patch('openrazer_daemon.misc.local_pairing_monitor.Monitor.from_netlink', return_value=native):
            monitor = LocalPairingMonitor(Mock(), Mock())
            create.assert_not_called()
            monitor.open()
            create.assert_called_once_with()
            self.assertEqual(native.filter_by.call_args_list, [unittest.mock.call(subsystem='usb'), unittest.mock.call(subsystem='hid')])
            native.start.assert_called_once_with()
            with patch('os.close', side_effect=AssertionError('Borrowed native FD close')):
                monitor.retire()
                monitor.close()
            self.assertIsNone(monitor.context)
            self.assertIsNone(monitor.monitor)
