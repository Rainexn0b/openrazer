# SPDX-License-Identifier: GPL-2.0-or-later

import os
import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests.local_dock_fakes import Export, gate, native_bus, wait
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.misc.local_dock_publication import LocalDockPublication


class LocalDockPublicationTest(unittest.TestCase):
    def setUp(self):
        self.stopped = Mock()
        self.owner = LocalDockPublication('unix:path=/fake/local-bus', self.stopped)
        self.bus = native_bus()

    def acquire(self):
        with patch.dict(os.environ, {'DBUS_SESSION_BUS_ADDRESS': self.owner.address}), \
                patch('dbus.Bus._shared_instances', {}), patch('dbus.SessionBus', return_value=self.bus):
            self.owner.acquire()

    def test_allocation_is_inert_and_admission_never_queues_or_replaces(self):
        self.assertIsNone(self.owner.bus)
        self.acquire()
        self.bus.request_name.assert_called_once_with('org.razer', 4)
        self.bus.set_exit_on_disconnect.assert_called_once_with(False)
        self.bus.add_signal_receiver.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.owner.acquire()

    def test_refuses_preexisting_shared_bus_without_touching_it(self):
        import dbus
        with patch.dict(os.environ, {'DBUS_SESSION_BUS_ADDRESS': self.owner.address}), \
                patch('dbus.Bus._shared_instances', {dbus.Bus.TYPE_SESSION: self.bus}), \
                patch('dbus.SessionBus') as factory:
            with self.assertRaises(RuntimeError):
                self.owner.acquire()
        factory.assert_not_called()
        self.assertIsNone(self.owner.bus)
        self.bus.close.assert_not_called()

    def test_refuses_incumbent_and_already_owned_reply_without_daemon_work(self):
        for result in (2, 3, 4):
            with self.subTest(result=result):
                self.owner = LocalDockPublication('unix:path=/fake/local-bus', self.stopped)
                self.bus = native_bus()
                self.bus.request_name.return_value = result
                with self.assertRaises(RuntimeError):
                    self.acquire()
                self.owner.close()
                self.bus.release_name.assert_not_called()
                self.bus.close.assert_called_once_with()

    def test_exact_exports_drain_before_name_or_bus_release(self):
        self.acquire()
        service = Export()
        self.owner.publish(service, '/org/razer')
        self.owner.publish(service, '/org/razer')
        self.assertEqual(len(service._locations), 1)
        with self.assertRaises(RuntimeError):
            self.owner.close()
        self.bus.close.assert_not_called()
        self.owner.unpublish(service)
        self.owner.close()
        self.bus.release_name.assert_called_once_with('org.razer')
        self.bus.close.assert_called_once_with()

    def test_failed_registration_and_unpublication_remain_retained(self):
        self.acquire()
        service = Export()
        error = OSError('registration failed')
        with patch.object(service, 'add_to_connection', side_effect=error):
            with self.assertRaises(OSError):
                self.owner.publish(service, '/org/razer')
        self.assertIs(self.owner._exports['/org/razer'], service)
        self.owner.unpublish(service)
        self.owner.publish(service, '/org/razer')
        with patch.object(service, 'remove_from_connection', side_effect=error):
            with self.assertRaises(OSError):
                self.owner.unpublish(service)
        self.assertIs(self.owner._exports['/org/razer'], service)
        self.bus.close.assert_not_called()

    def test_retirement_fences_late_publication_and_keeps_inflight_owner(self):
        self.acquire()
        service, barrier, errors = Export(), gate(), []
        original = service.add_to_connection

        def blocked(*args):
            barrier.entered.set()
            if not barrier.release.wait(3):
                raise RuntimeError('Missing fake release')
            original(*args)

        def run():
            try:
                self.owner.publish(service, '/org/razer')
            except BaseException as error:
                errors.append(error)

        with patch.object(service, 'add_to_connection', side_effect=blocked):
            worker = threading.Thread(target=run)
            worker.start()
            try:
                wait(self, barrier.entered)
                self.owner.retire()
                with self.assertRaises(RuntimeError):
                    self.owner.close()
                with self.assertRaises(RuntimeError):
                    self.owner.unpublish(service)
            finally:
                barrier.release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIs(self.owner._exports['/org/razer'], service)
        self.owner.unpublish(service)
        self.owner.close()

    def test_conflicting_export_cannot_displace_an_existing_owner(self):
        self.acquire()
        first, second = Export(), Export()
        self.owner.publish(first, '/org/razer')
        with self.assertRaises(RuntimeError):
            self.owner.publish(second, '/org/razer')
        self.owner.unpublish(second)
        self.assertIs(self.owner._exports['/org/razer'], first)

    def test_name_loss_requests_stop_without_reacquisition(self):
        self.acquire()
        self.owner._owner_changed('org.razer', ':1.234', ':1.999')
        self.stopped.assert_called_once_with()
        self.assertEqual(self.bus.request_name.call_count, 1)

    def test_opted_publication_hook_never_constructs_a_native_busname(self):
        root = object.__new__(DBusService)
        root._candidate_publication = self.owner
        root._pending_object_path = '/org/razer'
        with patch.object(self.owner, 'publish') as publish, patch.object(self.owner, 'unpublish') as unpublish, \
                patch('dbus.SessionBus') as bus:
            root._publish_dbus()
            root._unpublish_dbus()
        publish.assert_called_once_with(root, '/org/razer')
        unpublish.assert_called_once_with(root)
        bus.assert_not_called()
