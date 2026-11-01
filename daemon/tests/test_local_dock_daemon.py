# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dbus

from daemon.tests.local_dock_fakes import Monitor
from openrazer_daemon.daemon import RazerDaemon
from openrazer_daemon.hardware.accessory import RazerMouseDockPro
from openrazer_daemon.misc.device_lifecycle import DiscoveryCancelled
from openrazer_daemon.misc.local_dock_daemon import LocalDockDaemon


class LocalDockDaemonTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='local-dock-daemon-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config, self.intent = self.root / 'local.conf', self.root / 'intent.json'
        self.config.write_text('[Startup]\nrestore_persistence=false\n')
        self.config.chmod(0o600)
        self.options = SimpleNamespace(config_path=str(self.config), intent_path=str(self.intent))
        self.publication, self.stopped = Mock(), Mock()
        self.monitor = Monitor()
        self.daemon = LocalDockDaemon(self.options, self.publication, self.stopped)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        # Fault-injection contexts have exited; test disposal releases fakes only.
        self.daemon.close()

    def initialize(self):
        with patch('openrazer_daemon.misc.local_dock_daemon.LocalDockMonitor', return_value=self.monitor), \
                patch.object(self.daemon, '_load_devices') as load:
            self.daemon.initialize()
        return load

    def test_allocation_avoids_eager_legacy_constructor_and_all_io(self):
        with patch.object(RazerDaemon, '__init__', side_effect=AssertionError('Legacy startup')), \
                patch('os.open', side_effect=AssertionError('Allocation I/O')):
            daemon = LocalDockDaemon(self.options, self.publication, self.stopped)
        self.assertFalse(daemon._ready)
        self.assertIsNone(daemon._udev_observer)
        self.assertEqual(daemon._device_classes, [RazerMouseDockPro])
        self.assertIsNone(daemon._candidate_receiver_lifecycle)
        daemon.close()

    def test_configuration_and_intent_load_precede_only_dock_inventory(self):
        def inventory(**_kwargs):
            self.assertTrue(self.daemon._cohort.loaded)
            self.assertTrue(self.monitor.opened)
            self.assertTrue(self.monitor.started)
            self.assertFalse(self.daemon._config.getboolean('Startup', 'restore_persistence'))
            self.assertEqual(self.daemon._device_classes, [RazerMouseDockPro])
            self.publication.publish.assert_not_called()

        with patch('openrazer_daemon.misc.local_dock_daemon.LocalDockMonitor', return_value=self.monitor), \
                patch.object(self.daemon, '_load_devices', side_effect=inventory):
            self.daemon.initialize()
        self.assertTrue(self.daemon._ready)
        self.publication.publish.assert_called_once_with(self.daemon, '/org/razer')
        self.assertFalse(self.intent.exists())

    def test_bad_config_and_bad_intent_never_reach_inventory_or_publication(self):
        for bad_config in (True, False):
            with self.subTest(bad_config=bad_config):
                if bad_config:
                    self.config.write_text('[Startup]\nrestore_persistence=true\n')
                else:
                    self.config.write_text('[Startup]\nrestore_persistence=false\n')
                    self.intent.write_text('{malformed')
                    self.intent.chmod(0o600)
                daemon = LocalDockDaemon(self.options, self.publication, self.stopped)
                with patch.object(daemon, '_init_udev_monitor') as monitor, patch.object(daemon, '_load_devices') as load:
                    with self.assertRaises(ValueError):
                        daemon.initialize()
                monitor.assert_not_called()
                load.assert_not_called()
                self.publication.publish.assert_not_called()
                daemon.close()

    def test_cancelled_initialization_cannot_start_any_monitor_or_inventory(self):
        self.daemon.begin_close()
        with patch.object(self.daemon, '_init_udev_monitor') as monitor, patch.object(self.daemon, '_load_devices') as load:
            with self.assertRaises(DiscoveryCancelled):
                self.daemon.initialize()
        monitor.assert_not_called()
        load.assert_not_called()

    def test_partial_monitor_setup_failure_retains_exact_monitor_for_cleanup(self):
        self.monitor.open = Mock(side_effect=OSError('Setup failed'))
        with patch('openrazer_daemon.misc.local_dock_daemon.LocalDockMonitor', return_value=self.monitor):
            with self.assertRaises(OSError):
                self.daemon.initialize()
        self.assertIs(self.daemon._udev_observer, self.monitor)
        self.daemon.close()
        self.assertTrue(self.monitor.closed)
        self.publication.unpublish.assert_called_once_with(self.daemon)

    def test_successful_shutdown_is_query_free_and_unpublishes_root_last(self):
        self.initialize()
        for name in ('resume_devices', 'suspend_devices', 'write_persistence', '_write_persistence'):
            setattr(self.daemon, name, Mock(side_effect=AssertionError('Legacy shutdown side effect')))
        self.daemon.close()
        self.assertTrue(self.monitor.closed)
        self.assertTrue(self.daemon._closed)
        self.publication.unpublish.assert_called_once_with(self.daemon)
        self.assertEqual(self.daemon._lifecycle.claims, {})
        self.assertFalse(self.intent.exists())

    def test_failed_manager_cleanup_never_unpublishes_root_or_claims_closed(self):
        self.initialize()
        with patch.object(self.daemon._candidate_dock_discovery, 'close', return_value=False):
            with self.assertRaises(RuntimeError):
                self.daemon.close()
        self.assertFalse(self.daemon._closed)
        self.publication.unpublish.assert_not_called()

    def test_root_getters_are_gated_and_stop_does_not_call_legacy_quit(self):
        with self.assertRaises(dbus.DBusException):
            self.daemon.getDevices()
        self.initialize()
        self.assertEqual(self.daemon.getDevices(), [])
        with patch('openrazer_daemon.misc.local_dock_daemon.GLib.idle_add') as dispatch:
            self.daemon.stop()
            self.stopped.assert_not_called()
            dispatch.call_args.args[0]()
        self.daemon.quit(None)
        self.assertEqual(self.stopped.call_count, 2)
        self.daemon.begin_close()
        with self.assertRaises(dbus.DBusException):
            self.daemon.getDevices()

    def test_only_exact_dock_hid_events_can_reach_existing_dispatch(self):
        with patch.object(RazerDaemon, '_udev_input_event') as dispatch:
            for name in ('0003:1532:00E7.0001', '0003:1532:00E8.0001', 'virtual', '0003:FFFF:00A4.0001'):
                self.daemon._udev_input_event(SimpleNamespace(sys_name=name))
            dispatch.assert_not_called()
            event = SimpleNamespace(sys_name='0003:1532:00A4.0001')
            self.daemon._udev_input_event(event)
            dispatch.assert_called_once_with(event)

    def test_no_legacy_startup_workers_or_persistence_path_are_selected(self):
        with patch.object(RazerDaemon, '_init_screensaver_monitor', side_effect=AssertionError('Screensaver')), \
                patch.object(RazerDaemon, '_init_autosave_persistence', side_effect=AssertionError('Autosave')), \
                patch.object(RazerDaemon, '_init_signals', side_effect=AssertionError('Legacy signals')):
            self.initialize()
        self.assertIsNone(self.daemon._persistence_file)
        self.assertFalse(hasattr(self.daemon, '_autosave_persistence'))
