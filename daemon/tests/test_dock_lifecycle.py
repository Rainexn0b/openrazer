# SPDX-License-Identifier: GPL-2.0-or-later

"""Real coordinator/collection/session cores with barrier-driven fake publication."""

import errno
import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests.test_dock_transport import PARENT, TARGET, ScriptIO
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockControl, DockSetting, DockTarget


class FakeChild:
    def __init__(self, test, session, ready):
        self.test, self.session, self.ready = test, session, ready
        self.serial = session.target.serial
        self.identity = None
        self.closed = 0
        self.publish_error = self.unpublish_error = False

    def register_parent(self, parent):
        self.identity = parent.identity

    def _publish_dbus(self):
        self.test.outside_lock()
        self.test.assertIsNone(self.ready(), 'Candidate was ready before collection commit')
        self.test.assertNotIn(self.serial, self.test.bus)
        self.test.bus[self.serial] = self
        self.test.publishing(self)
        if self.publish_error:
            raise OSError(errno.EIO, 'Partial publication')

    def _unpublish_dbus(self):
        self.test.outside_lock()
        self.test.unpublishing(self)
        if self.unpublish_error:
            raise OSError(errno.EIO, 'Cannot unpublish')
        if self.test.bus.get(self.serial) is self:
            del self.test.bus[self.serial]

    def close(self):
        self.test.outside_lock()
        self.closed += 1


class DockLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.state = DeviceLifecycle()
        self.lock = self.state.lock
        self.collection = DeviceCollection()
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.parent = self.collection[PARENT].identity
        self.io = ScriptIO(self)
        self.bus, self.services, self.controls = {}, [], []
        self.constructing = lambda service: None
        self.publishing = lambda service: None
        self.unpublishing = lambda service: None
        self.owner_thread = threading.get_ident()
        self.manager = DockLifecycle(self.state, self.collection, self.factory, control_factory=self.control_factory, logger=Mock())
        self.addCleanup(self.cleanup)

    def outside_lock(self):
        self.assertFalse(self.lock._is_owned(), 'Collection lock held across a factory/publication/cleanup')
        self.assertNotEqual(threading.get_ident(), self.owner_thread, 'Live registration ran on request thread')

    def control_factory(self, path, parent, current):
        self.outside_lock()
        control = DockControl(path, parent, current, io=self.io)
        self.controls.append(control)
        return control

    def factory(self, session, ready):
        self.outside_lock()
        service = FakeChild(self, session, ready)
        self.services.append(service)
        self.constructing(service)
        return service

    def cleanup(self):
        # Blocking shutdown runs on an external thread; never on a request/GLib
        # dispatch thread in production. Hooks remain outside the collection lock.
        self.constructing = self.publishing = self.unpublishing = lambda service: None
        for service in self.services:
            service.unpublish_error = False
        result = []
        thread = threading.Thread(target=lambda: result.append(self.manager.close()))
        thread.start()
        thread.join(3)
        self.assertFalse(thread.is_alive(), 'Coordinator shutdown failed to drain')
        self.assertEqual(result, [True])
        self.assertEqual(list(self.io.script), [])
        self.assertEqual(self.state.quarantined, {})
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.bus, {})

    def discovery(self, target=TARGET):
        self.io.up()
        self.io.step('read', 'mouse_identity', target.header() + b'\n')
        self.io.up()

    def refresh(self, target=TARGET, *, new=True, parent=None):
        self.discovery(target)
        if new:
            self.discovery(target)
        return self.manager.refresh(parent or self.parent, '/fake/' + PARENT)

    def assert_error(self, future, code):
        with self.assertRaises(OSError) as raised:
            future.result(3)
        self.assertEqual(raised.exception.errno, code)

    @staticmethod
    def block(entered, release):
        entered.set()
        if not release.wait(3):
            raise RuntimeError('Missing barrier release')

    def test_worker_registration_uses_real_route_and_shared_claim_maps(self):
        identity = self.refresh().result(3)
        service = self.services[0]
        self.assertIs(self.collection[TARGET.serial].identity, identity)
        self.assertIs(service.ready(), identity)
        self.assertIs(self.bus[TARGET.serial], service)
        self.assertEqual(identity.route.physical_id, PARENT)
        self.assertEqual(identity.route.device_id, PARENT + '/slot1')
        self.assertEqual(identity.route.parent_serial, 'DOCK123')
        self.assertEqual(identity.route.slot, 1)
        self.assertIs(self.state.claims[TARGET.serial], self.state.epochs[identity.route.device_id])
        self.assertTrue(self.state.claims[TARGET.serial].published)
        self.assertTrue(all(name in ('mouse_connected', 'mouse_identity') for _, name, _ in self.io.calls))

    def test_identical_refresh_does_not_duplicate_construct_publish_or_generation(self):
        identity = self.refresh().result(3)
        repeated = self.refresh(new=False).result(3)
        self.assertIs(repeated, identity)
        self.assertEqual(len(self.services), 1)
        self.assertEqual(len(self.controls), 1)

    def test_unknown_error_keeps_child_and_claim_but_fails_readiness(self):
        identity = self.refresh().result(3)
        service = self.services[0]
        for code in (errno.EAGAIN, errno.ENOTCONN, errno.EIO, errno.ENODEV):
            self.io.step('read', 'mouse_connected', OSError(code, 'Unknown route'))
            self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), code)
            self.assertIs(self.collection[TARGET.serial].identity, identity)
            self.assertIsNone(service.ready())
            with self.assertRaises(OSError) as raised:
                service.session.read(DockSetting.POLL_RATE)
            self.assertEqual(raised.exception.errno, errno.ESTALE)
            self.assertEqual(service.closed, 0)
        self.assertIs(self.refresh(new=False).result(3), identity)
        self.assertIs(service.ready(), identity)

    def test_down_removes_only_child_and_drains_without_mouse_query(self):
        self.refresh().result(3)
        self.io.step('read', 'mouse_connected', b'0\n')
        self.assertIsNone(self.manager.refresh(self.parent, '/fake/' + PARENT).result(3))
        self.assertEqual(self.collection.serials(), ['DOCK123'])
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.state.epochs, {})
        self.assertEqual(self.services[0].closed, 1)

    def test_generation_or_serial_replacement_drains_old_before_publication(self):
        old = self.refresh().result(3)
        first = self.services[-1]
        replacement = DockTarget(TARGET.instance, TARGET.generation + 1, TARGET.serial)
        new = self.refresh(replacement).result(3)
        self.assertGreater(new.generation, old.generation)
        self.assertIsNone(first.ready())
        self.assertEqual(first.closed, 1)
        self.assertIs(self.bus[TARGET.serial], self.services[-1])
        another = DockTarget(TARGET.instance, replacement.generation + 1, 'ANOTHER')
        last = self.refresh(another).result(3)
        self.assertGreater(last.generation, new.generation)
        self.assertNotIn(TARGET.serial, self.collection)
        self.assertEqual(set(self.bus), {'ANOTHER'})
        self.assertEqual(set(self.state.claims), {'ANOTHER'})

    def test_exact_serial_collision_never_removes_or_closes_receiver(self):
        receiver = Mock()
        self.collection.add('0003:1532:00E8.0002', TARGET.serial, receiver)
        owner = self.collection[TARGET.serial].identity
        self.discovery()
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        self.assertTrue(self.collection.is_current(owner))
        receiver.close.assert_not_called()
        self.assertEqual(self.services, [])
        self.assertEqual(self.state.epochs, {})
        self.assertEqual(self.state.claims, {})

    def test_quarantined_serial_claim_blocks_even_without_collection_entry(self):
        epoch = self.state.observe(type('Event', (), {'sys_name': 'receiver', 'sys_path': '/fake/receiver'})())
        self.state.reserve_serial(epoch, TARGET.serial, self.collection)
        self.state.retire(epoch.device_id)
        retained = Mock()
        self.state.quarantine(epoch, retained)
        self.discovery()
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        self.assertIs(self.state.claims[TARGET.serial], epoch)
        self.assertIs(self.state.quarantined[epoch], retained)
        self.state.quarantined.clear()
        self.state.release_claim(epoch)

    def test_equal_looking_parent_is_rejected_without_work_or_io(self):
        clone = DeviceIdentity(self.parent.route, self.parent.serial, self.parent.generation)
        self.assert_error(self.manager.refresh(clone, '/fake/' + PARENT), errno.ECANCELED)
        self.assertEqual(self.manager._parents, {})
        self.assertEqual(self.state.workers, set())
        self.assertIsNone(self.manager.detach(clone).result(3))

    def test_constructor_failure_releases_claim_without_followup_identity_query(self):
        def fail(_service):
            raise OSError(errno.ENOMEM, 'Construction failed')
        self.constructing = fail
        self.discovery()
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.ENOMEM)
        self.assertEqual(self.collection.serials(), ['DOCK123'])
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.state.epochs, {})
        self.assertEqual(self.bus, {})

    def test_constructor_cannot_use_session_before_publication(self):
        failures = []

        def premature(service):
            try:
                service.session.write(DockSetting.POLL_RATE, (8000,))
            except OSError as error:
                failures.append(error.errno)
        self.constructing = premature
        self.refresh().result(3)
        self.assertEqual(failures, [errno.ESTALE])

    def test_postconstruction_identity_change_rolls_back_without_publication(self):
        self.discovery()
        self.discovery(DockTarget(TARGET.instance, TARGET.generation + 1, 'OTHER'))
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.ESTALE)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.services[0].closed, 1)

    def test_partial_publication_failure_unpublishes_and_releases_claim(self):
        self.constructing = lambda service: setattr(service, 'publish_error', True)
        self.assert_error(self.refresh(), errno.EIO)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.services[0].closed, 1)

    def test_child_epoch_retired_during_publish_cannot_commit_or_retire_new_epoch(self):
        replacement = []

        def cancel(_service):
            with self.lock:
                key = PARENT + '/slot1'
                self.state.retire(key)
                replacement.append(self.state.observe(type('Event', (), {'sys_name': key, 'sys_path': '/foreign'})()))
        self.publishing = cancel
        self.assert_error(self.refresh(), errno.ECANCELED)
        self.assertTrue(self.state.current(replacement[0]))
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertNotIn(TARGET.serial, self.collection)
        with self.lock:
            self.state.retire(replacement[0].device_id)

    def test_unpublish_failure_quarantines_and_blocks_queries_until_cleanup(self):
        self.refresh().result(3)
        old = self.services[0]
        old.unpublish_error = True
        self.io.step('read', 'mouse_connected', b'0\n')
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        self.assertNotIn(TARGET.serial, self.collection)
        self.assertIsNone(old.ready())
        self.assertEqual(old.closed, 1)
        self.assertEqual(len(self.state.quarantined), 1)
        self.assertIn(TARGET.serial, self.state.claims)
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        old.unpublish_error = False
        self.refresh().result(3)
        self.assertEqual(old.closed, 1, 'Successful callbacks were retried with the failed unpublish')
        self.assertEqual(self.state.quarantined, {})
        self.assertIs(self.bus[TARGET.serial], self.services[-1])

    def test_failed_parent_cleanup_retains_replug_barrier_until_unpublish_drains(self):
        self.refresh().result(3)
        old = self.services[0]
        old.unpublish_error = True
        self.assert_error(self.manager.detach(self.parent), errno.EBUSY)
        self.assertIn(TARGET.serial, self.state.claims)
        self.assertIsNone(old.ready())
        self.assertIn(PARENT, self.manager._parents)
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        old.unpublish_error = False
        self.manager.detach(self.parent).result(3)
        self.assertEqual(self.manager._parents, {})
        self.assertEqual(self.state.claims, {})
        self.refresh().result(3)
        self.assertEqual(len(self.controls), 2)
        self.assertEqual(old.closed, 1)

    def test_detach_during_slow_discovery_fences_result_and_coalesces_requests(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(_payload):
            self.block(entered, release)
            return TARGET.header() + b'\n'
        self.io.up()
        self.io.step('read', 'mouse_identity', blocked)
        future = self.manager.refresh(self.parent, '/fake/' + PARENT)
        try:
            self.assertTrue(entered.wait(2))
            self.assertIs(self.manager.refresh(self.parent, '/fake/' + PARENT), future)
            cleanup = self.manager.detach(self.parent)
            self.assertFalse(cleanup.done())
            self.assertTrue(self.lock.acquire(timeout=1))
            self.lock.release()
        finally:
            release.set()
        self.assert_error(future, errno.ESTALE)
        self.assertIsNone(cleanup.result(3))
        self.assertEqual(self.services, [])
        self.assertEqual(self.manager._parents, {})

    def test_detach_during_factory_holds_claim_until_constructor_drains(self):
        entered, release = threading.Event(), threading.Event()
        self.constructing = lambda service: self.block(entered, release)
        self.discovery()
        future = self.manager.refresh(self.parent, '/fake/' + PARENT)
        try:
            self.assertTrue(entered.wait(2))
            cleanup = self.manager.detach(self.parent)
            self.assertIn(TARGET.serial, self.state.claims)
            self.assertIsNone(self.services[0].ready())
            self.assertNotIn(TARGET.serial, self.collection)
        finally:
            release.set()
        self.assert_error(future, errno.ECANCELED)
        cleanup.result(3)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.services[0].closed, 1)

    def test_detach_during_publish_never_commits_candidate(self):
        entered, release = threading.Event(), threading.Event()
        self.publishing = lambda service: self.block(entered, release)
        future = self.refresh()
        try:
            self.assertTrue(entered.wait(2))
            self.assertIn(TARGET.serial, self.bus)
            self.assertNotIn(TARGET.serial, self.collection)
            cleanup = self.manager.detach(self.parent)
            self.assertIsNone(self.services[0].ready())
        finally:
            release.set()
        self.assert_error(future, errno.ECANCELED)
        cleanup.result(3)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})

    def test_thread_start_failure_leaves_cleanup_owned_for_shutdown(self):
        with patch('openrazer_daemon.misc.dock_lifecycle.threading.Thread.start', side_effect=RuntimeError('No thread')):
            future = self.manager.refresh(self.parent, '/fake/' + PARENT)
        with self.assertRaisesRegex(RuntimeError, 'No thread'):
            future.result(3)
        self.assertEqual(self.state.workers, set())
        self.refresh().result(3)
        with patch('openrazer_daemon.misc.dock_lifecycle.threading.Thread.start', side_effect=RuntimeError('No cleanup thread')):
            future = self.manager.detach(self.parent)
        with self.assertRaisesRegex(RuntimeError, 'No cleanup thread'):
            future.result(3)
        self.assertNotIn(TARGET.serial, self.collection)
        self.assertIn(TARGET.serial, self.state.claims)
        self.assertIn(TARGET.serial, self.bus)

    def test_parent_replug_cannot_reuse_old_pin_or_retire_new_parent(self):
        old = self.refresh().result(3)
        del self.collection[PARENT]
        self.collection.add(PARENT, 'DOCK123', Mock())
        new_parent = self.collection[PARENT].identity
        self.assert_error(self.manager.refresh(new_parent, '/fake/' + PARENT), errno.EBUSY)
        self.manager.detach(self.parent).result(3)
        self.assertTrue(self.collection.is_current(new_parent))
        self.assertFalse(self.collection.is_current(old))
        new = self.refresh(parent=new_parent).result(3)
        self.assertGreater(new.generation, old.generation)
        self.assertEqual(len(self.controls), 2)

    def test_external_child_replacement_is_never_deleted_by_old_cleanup(self):
        identity = self.refresh().result(3)
        del self.collection[identity.route.device_id]
        foreign = Mock()
        self.collection.add(identity.route.device_id, 'FOREIGN', foreign, route=identity.route)
        current = self.collection['FOREIGN'].identity
        self.manager.detach(self.parent).result(3)
        self.assertTrue(self.collection.is_current(current))
        foreign.close.assert_not_called()

    def test_close_drains_workers_without_holding_collection_lock(self):
        entered, release, retired = threading.Event(), threading.Event(), threading.Event()

        def blocked(_payload):
            self.block(entered, release)
            return TARGET.header() + b'\n'
        self.io.up()
        self.io.step('read', 'mouse_identity', blocked)
        future = self.manager.refresh(self.parent, '/fake/' + PARENT)
        result = []
        try:
            self.assertTrue(entered.wait(2))
            original = self.controls[0].retire

            def retire():
                original()
                retired.set()
            self.controls[0].retire = retire
            closer = threading.Thread(target=lambda: result.append(self.manager.close()))
            closer.start()
            self.assertTrue(retired.wait(2))
            self.assertTrue(closer.is_alive())
            self.assertTrue(self.lock.acquire(timeout=1))
            self.lock.release()
        finally:
            release.set()
        closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertEqual(result, [True])
        self.assert_error(future, errno.ESTALE)
        self.assertEqual(self.state.workers, set())
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.ECANCELED)

    def test_worker_remains_owned_through_future_callbacks(self):
        entered, release = threading.Event(), threading.Event()
        future = self.refresh()

        def callback(_future):
            self.block(entered, release)
        # The publication barrier keeps the replacement worker in flight until
        # callback registration; Future cannot run it on the request thread.
        future.result(3)
        publishing, publish_release = threading.Event(), threading.Event()
        self.publishing = lambda service: self.block(publishing, publish_release)
        replacement = DockTarget(TARGET.instance, TARGET.generation + 1, TARGET.serial)
        future = self.refresh(replacement)
        try:
            self.assertTrue(publishing.wait(2))
            future.add_done_callback(callback)
            publish_release.set()
            self.assertTrue(entered.wait(2))
            with self.lock:
                self.assertTrue(self.manager._workers)
                self.assertTrue(self.state.workers)
        finally:
            publish_release.set()
            release.set()
        future.result(3)

    def test_slow_unpublish_does_not_block_an_unrelated_dock(self):
        self.refresh().result(3)
        entered, release = threading.Event(), threading.Event()

        def unpublish(service):
            if service.serial == TARGET.serial:
                self.block(entered, release)
        self.unpublishing = unpublish
        cleanup = self.manager.detach(self.parent)
        try:
            self.assertTrue(entered.wait(2))
            self.assertNotIn(TARGET.serial, self.collection)
            self.assertIn(TARGET.serial, self.state.claims)
            second = '0003:1532:00A4.0002'
            with self.lock:
                self.collection.add(second, 'DOCK456', Mock())
                parent = self.collection[second].identity
            target = DockTarget(18, 1, 'SECOND')
            self.discovery(target)
            self.discovery(target)
            future = self.manager.refresh(parent, '/fake/' + second)
            self.assertEqual(future.result(2).serial, 'SECOND')
            self.assertFalse(cleanup.done())
        finally:
            release.set()
        cleanup.result(3)

    def test_shutdown_is_rejected_from_an_owned_future_callback(self):
        entered, release, called = threading.Event(), threading.Event(), threading.Event()
        self.publishing = lambda service: self.block(entered, release)
        future = self.refresh()
        errors = []

        def callback(_future):
            try:
                self.manager.close()
            except RuntimeError as error:
                errors.append(str(error))
            called.set()
        try:
            self.assertTrue(entered.wait(2))
            future.add_done_callback(callback)
        finally:
            release.set()
        future.result(3)
        self.assertTrue(called.wait(2))
        self.assertEqual(len(errors), 1)
        self.assertFalse(self.manager._stopping)
