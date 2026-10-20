# SPDX-License-Identifier: GPL-2.0-or-later

"""Fake integration fixtures must never start on an ordinary desktop bus."""

import os
import unittest
from unittest.mock import Mock, patch

from pylib.tests.integration_tests._fake_daemon import FakeDaemonTestCase


class IsolatedHarnessTest(unittest.TestCase):
    def test_missing_private_bus_marker_skips_before_connecting(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch('pylib.tests.integration_tests._fake_daemon.dbus.SessionBus') as connect:
                with self.assertRaises(unittest.SkipTest):
                    FakeDaemonTestCase.setUpClass()
        connect.assert_not_called()

    def test_existing_owner_is_rejected_before_creating_fixtures(self):
        with patch.dict(os.environ, {'OPENRAZER_FAKE_TEST_BUS': '1'}):
            with patch('pylib.tests.integration_tests._fake_daemon.dbus.SessionBus') as connect:
                connect.return_value.name_has_owner.return_value = True
                with patch('pylib.tests.integration_tests._fake_daemon.tempfile.TemporaryDirectory') as temporary:
                    with self.assertRaisesRegex(RuntimeError, 'already has an OpenRazer owner'):
                        FakeDaemonTestCase.setUpClass()
        temporary.assert_not_called()

    def check_startup_cleanup(self, start_error=None, ready_error=None):
        class OwnedFakeCase(FakeDaemonTestCase):
            DEVICES = (('fake-model', 'TESTSERIAL'),)
            check_daemon_log = Mock()

        context = Mock()
        ready, child_ready = Mock(), Mock()
        context.Pipe.return_value = ready, child_ready
        context.Process.return_value.start.side_effect = start_error
        context.Process.return_value.is_alive.return_value = False
        context.Process.return_value.exitcode = 0
        ready.poll.return_value = True
        ready.recv.side_effect = ready_error
        with patch.dict(os.environ, {'OPENRAZER_FAKE_TEST_BUS': '1'}):
            with patch('pylib.tests.integration_tests._fake_daemon.dbus.SessionBus') as connect:
                connect.return_value.name_has_owner.return_value = False
                with patch('pylib.tests.integration_tests._fake_daemon.multiprocessing.get_context', return_value=context):
                    with patch('pylib.tests.integration_tests._fake_daemon.FakeDevice') as device:
                        try:
                            with self.assertRaises(type(start_error or ready_error)):
                                OwnedFakeCase.setUpClass()
                        finally:
                            OwnedFakeCase.doClassCleanups()
        self.assertEqual(OwnedFakeCase.tearDown_exceptions, [])
        ready.close.assert_called()
        child_ready.close.assert_called()
        device.return_value.close.assert_called_once()
        context.Process.return_value.close.assert_called_once()

    def test_spawn_failure_releases_pipes_fake_endpoints_and_process(self):
        self.check_startup_cleanup(start_error=RuntimeError('spawn failed'))

    def test_readiness_failure_still_closes_the_owned_child_process(self):
        self.check_startup_cleanup(ready_error=EOFError('child exited'))
