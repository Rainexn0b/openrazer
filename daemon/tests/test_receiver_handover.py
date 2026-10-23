# SPDX-License-Identifier: GPL-2.0-or-later

"""Cooperative source fence and real dock coordinator; no legacy opt-in implied."""

import errno
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from daemon.tests import test_dock_lifecycle as lifecycle_harness
from daemon.tests.test_dock_transport import PARENT, TARGET, ScriptIO
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.device_lifecycle import ConstructionResources, DeviceLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockTarget
from openrazer_daemon.misc.receiver_handover import CooperativeReceiver, ReceiverOperations


RECEIVER = '0003:1532:00E8.0002'


class FakeReceiver:
    def __init__(self, test, serial):
        self.test, self.serial = test, serial
        self.operations = ReceiverOperations(test.state)
        self.unpublish_error = self.cleanup_error = False
        self.unpublishes = self.cleanups = 0
        self.identity = None
        self.test.bus[serial] = self

    def register_parent(self, parent):
        self.identity = parent.identity

    def _unpublish_dbus(self):
        self.test.outside_lock()
        self.unpublishes += 1
        self.test.source_unpublishing(self)
        if self.unpublish_error:
            raise OSError(errno.EIO, 'Receiver D-Bus detach failed')
        if self.test.bus.get(self.serial) is self:
            del self.test.bus[self.serial]

    def resources_close(self):
        self.test.outside_lock()
        self.cleanups += 1
        self.test.source_cleaning(self)
        if self.cleanup_error:
            raise OSError(errno.EIO, 'Receiver worker cleanup failed')

    def close(self):
        raise AssertionError('Legacy DPI/mode-querying close must never run for handover')


class ReceiverHandoverTest(unittest.TestCase):
    io: ScriptIO
    manager: DockLifecycle
    services: list
    controls: list
    parent: DeviceIdentity
    state: DeviceLifecycle
    collection: DeviceCollection
    bus: dict
    lock: object
    outside_lock = lifecycle_harness.DockLifecycleTest.outside_lock
    control_factory = lifecycle_harness.DockLifecycleTest.control_factory
    factory = lifecycle_harness.DockLifecycleTest.factory
    discovery = lifecycle_harness.DockLifecycleTest.discovery
    refresh = lifecycle_harness.DockLifecycleTest.refresh
    assert_error = lifecycle_harness.DockLifecycleTest.assert_error
    block = staticmethod(lifecycle_harness.DockLifecycleTest.block)

    def setUp(self):
        self.sources = []
        self.source_unpublishing = self.source_cleaning = lambda service: None
        lifecycle_harness.DockLifecycleTest.setUp(self)
        self.receiver = self.enroll()
        self.service = self.receiver.service

    def enroll(self, device_id=RECEIVER, serial=TARGET.serial):
        service = FakeReceiver(self, serial)
        with self.lock:
            epoch = self.state.observe(SimpleNamespace(sys_name=device_id, sys_path='/fake/' + device_id))
            self.state.reserve_serial(epoch, serial, self.collection)
            self.collection.add(device_id, serial, service)
            epoch.published = True
            cleanup = ConstructionResources()
            cleanup.own(service.resources_close)
            owner = CooperativeReceiver(self.state, self.collection, service.identity, epoch, service,
                                        service.operations, cleanup, logger=Mock())
        self.sources.append(owner)
        return owner

    def cleanup(self):
        self.source_unpublishing = self.source_cleaning = lambda service: None
        for source in self.sources:
            source.service.unpublish_error = source.service.cleanup_error = False
        errors = []

        def drain():
            try:
                for source in self.sources:
                    if not source._retired:
                        source.begin(source.identity.serial)
                    with self.state.gate(source.identity.route.device_id):
                        if not source.drain():
                            raise AssertionError('Source cleanup did not drain')
                        source.release()
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=drain)
        worker.start()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        lifecycle_harness.DockLifecycleTest.cleanup(self)

    def handover(self, source=None, target=TARGET):
        for _ in range(4):
            self.discovery(target)
        return self.manager.handover(self.parent, '/fake/' + PARENT, source or self.receiver)

    def test_exact_serial_handover_reuses_path_only_after_source_drains(self):
        old = self.receiver.identity
        self.manager.settings.request(TARGET.serial, lifecycle_harness.DockSetting.POLL_RATE, (8000,))
        new = self.handover().result(3)
        self.assertGreater(new.generation, old.generation)
        self.assertIs(self.collection[TARGET.serial].identity, new)
        self.assertFalse(self.collection.is_current(old))
        self.assertIs(self.bus[TARGET.serial], self.services[-1])
        self.assertEqual(self.service.unpublishes, 1)
        self.assertEqual(self.service.cleanups, 1)
        self.assertEqual(self.receiver.epoch.serial, '')
        self.assertIs(self.state.claims[TARGET.serial], self.state.epochs[new.route.device_id])
        self.assertTrue(self.manager.setting_snapshot(new, lifecycle_harness.DockSetting.POLL_RATE).pending)
        self.assertTrue(all(operation == 'read' for operation, _, _ in self.io.calls))
        with self.assertRaises(OSError):
            with self.service.operations.operation():
                self.fail('Retired receiver accepted work')

    def test_wrong_target_serial_preserves_original_receiver(self):
        self.discovery(DockTarget(17, 23, 'OTHER'))
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ESTALE)
        self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertIs(self.bus[TARGET.serial], self.service)
        self.assertEqual(self.service.unpublishes, 0)
        self.assertEqual(self.service.cleanups, 0)
        with self.service.operations.operation():
            pass

    def test_unverified_destination_does_not_surrender_source(self):
        for content, code in ((b'0\n', None), (OSError(errno.EAGAIN, 'Unknown'), errno.EAGAIN), (b'', errno.EPROTO)):
            self.io.step('read', 'mouse_connected', content)
            future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
            if code is None:
                self.assertIsNone(future.result(3))
            else:
                self.assert_error(future, code)
            self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.service.unpublishes, 0)

    def test_target_changes_before_surrender_leave_source_live(self):
        self.discovery()
        self.discovery(DockTarget(17, 24, TARGET.serial))
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ESTALE)
        self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.state.claims[TARGET.serial], self.receiver.epoch)
        self.assertEqual(self.services, [])

    def test_source_operation_drains_without_holding_collection_lock(self):
        entered, release = threading.Event(), threading.Event()
        retired = threading.Event()
        original = self.service.operations.retire

        def retire():
            original()
            retired.set()
        self.service.operations.retire = retire

        def source_work():
            with self.service.operations.operation():
                self.block(entered, release)
        source_worker = threading.Thread(target=source_work)
        source_worker.start()
        future = None
        try:
            self.assertTrue(entered.wait(2))
            future = self.handover()
            self.assertTrue(retired.wait(2))
            self.assertFalse(future.done())
            self.assertNotIn(TARGET.serial, self.collection)
            self.assertIs(self.bus[TARGET.serial], self.service)
            self.assertIs(self.state.claims[TARGET.serial], self.receiver.epoch)
            self.assertTrue(self.lock.acquire(timeout=1))
            self.lock.release()
            with self.assertRaises(OSError):
                with self.service.operations.operation():
                    pass
        finally:
            release.set()
            source_worker.join(3)
        self.assertFalse(source_worker.is_alive())
        self.assertIsNotNone(future.result(3))

    def test_partial_source_unpublish_keeps_claim_quarantined_and_blocks_child(self):
        self.service.unpublish_error = True
        self.discovery()
        self.discovery()
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.EBUSY)
        self.assertNotIn(TARGET.serial, self.collection)
        self.assertIs(self.state.claims[TARGET.serial], self.receiver.epoch)
        self.assertIs(self.state.quarantined[self.receiver.epoch], self.receiver)
        self.assertEqual(self.services, [])
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        cleanups = self.service.cleanups
        self.service.unpublish_error = False
        new = self.refresh().result(3)
        self.assertEqual(self.service.cleanups, cleanups)
        self.assertEqual(new.serial, TARGET.serial)
        self.assertEqual(self.state.quarantined, {})

    def test_source_resource_failure_never_allows_duplicate_publication(self):
        self.service.cleanup_error = True
        self.discovery()
        self.discovery()
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.EBUSY)
        self.assertNotIn(TARGET.serial, self.bus)
        self.assertIs(self.state.claims[TARGET.serial], self.receiver.epoch)
        self.assertIn(self.receiver.epoch, self.state.quarantined)
        unpublishes = self.service.unpublishes
        self.service.cleanup_error = False
        self.refresh().result(3)
        self.assertEqual(self.service.unpublishes, unpublishes)

    def test_destination_changes_after_surrender_never_republishes_old_receiver(self):
        self.discovery()
        self.discovery()
        self.discovery(DockTarget(17, 24, 'OTHER'))
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ESTALE)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.services, [])
        self.assertNotIn(TARGET.serial, self.state.claims)
        self.assertFalse(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.service.cleanups, 1)

    def test_source_serial_claim_cannot_be_taken_during_unpublish(self):
        collision = []

        def unpublish(_service):
            with self.lock:
                epoch = self.state.observe(SimpleNamespace(sys_name='competing', sys_path='/fake/competing'))
                try:
                    self.state.reserve_serial(epoch, TARGET.serial, self.collection)
                except OSError as error:
                    collision.append(error.errno)
                finally:
                    self.state.retire('competing')
        self.source_unpublishing = unpublish
        self.handover().result(3)
        self.assertEqual(collision, [errno.EBUSY])

    def test_destination_constructor_failure_releases_transferred_claim(self):
        def fail(_service):
            raise OSError(errno.ENOMEM, 'Child factory failed')
        self.constructing = fail
        for _ in range(3):
            self.discovery()
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ENOMEM)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertFalse(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.service.unpublishes, 1)

    def test_source_enrollment_is_exact_once_and_never_pid_only(self):
        for name, value in (('identity', self.receiver.identity), ('epoch', self.receiver.epoch), ('service', self.service), ('operations', self.service.operations)):
            with self.assertRaises(AttributeError):
                setattr(self.receiver, name, value)
        with self.assertRaises(ValueError):
            CooperativeReceiver(self.state, self.collection, self.receiver.identity, self.receiver.epoch, self.service,
                                self.service.operations, ConstructionResources())
        clone = DeviceIdentity(self.receiver.identity.route, self.receiver.identity.serial, self.receiver.identity.generation)
        with self.assertRaises(ValueError):
            CooperativeReceiver(self.state, self.collection, clone, self.receiver.epoch, self.service,
                                ReceiverOperations(self.state), ConstructionResources())
        for bad in (None, self.service, Mock(identity=self.receiver.identity)):
            with self.assertRaises(ValueError):
                self.manager.handover(self.parent, '/fake/' + PARENT, bad).result(3)
        self.assertEqual(self.io.calls, [])
        self.assertTrue(self.collection.is_current(self.receiver.identity))

    def test_parent_detach_before_surrender_preserves_source_and_fences_late_result(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(_payload):
            self.block(entered, release)
            return TARGET.header() + b'\n'
        self.discovery()
        self.io.up()
        self.io.step('read', 'mouse_identity', blocked)
        future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
        try:
            self.assertTrue(entered.wait(2))
            cleanup = self.manager.detach(self.parent)
        finally:
            release.set()
        self.assert_error(future, errno.ESTALE)
        cleanup.result(3)
        self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.service.cleanups, 0)

    def test_parent_detach_during_source_drain_owns_cleanup_without_postdetach_query(self):
        entered, release = threading.Event(), threading.Event()
        self.source_unpublishing = lambda _service: self.block(entered, release)
        self.discovery()
        self.discovery()
        future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
        try:
            self.assertTrue(entered.wait(2))
            cleanup = self.manager.detach(self.parent)
            self.assertFalse(cleanup.done())
            self.assertIs(self.state.claims[TARGET.serial], self.receiver.epoch)
        finally:
            release.set()
        self.assert_error(future, errno.ECANCELED)
        cleanup.result(3)
        self.assertNotIn(TARGET.serial, self.state.claims)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.manager._parents, {})
        self.assertEqual(self.service.cleanups, 1)

    def test_handover_rejects_coalescing_behind_another_request(self):
        entered, release = threading.Event(), threading.Event()

        def blocked(_payload):
            self.block(entered, release)
            return b'0\n'
        self.io.step('read', 'mouse_connected', blocked)
        refreshing = self.manager.refresh(self.parent, '/fake/' + PARENT)
        try:
            self.assertTrue(entered.wait(2))
            self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.EBUSY)
        finally:
            release.set()
        self.assertIsNone(refreshing.result(3))
        self.assertTrue(self.collection.is_current(self.receiver.identity))

    def test_source_rebind_or_direct_epoch_replacement_is_not_touched(self):
        old = self.receiver.identity
        self.receiver.begin(old.serial)
        epoch = self.state.observe(SimpleNamespace(sys_name=RECEIVER, sys_path='/fake/replug'))
        self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ESTALE)
        self.assertTrue(self.state.current(epoch))
        with self.assertRaises(OSError):
            self.state.reserve_serial(epoch, old.serial, self.collection)
        self.assertEqual(self.io.calls, [])
        self.state.retire(RECEIVER)

    def test_queued_handover_rechecks_source_before_any_destination_query(self):
        with self.state.gate(PARENT + '/slot1'):
            future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
            self.receiver.begin(TARGET.serial)
        self.assert_error(future, errno.ESTALE)
        self.assertEqual(self.io.calls, [])
        self.assertEqual(self.controls, [])

    def test_transfer_rejects_other_routes_and_keeps_source_claim(self):
        self.receiver.begin(TARGET.serial)
        result = []
        worker = threading.Thread(target=lambda: result.append(self.receiver.drain()))
        worker.start()
        worker.join(3)
        self.assertEqual(result, [True])
        for device_id in ('0003:1532:00E7.0003', '0003:1532:00A4.0001/slot2', 'uncharacterized'):
            epoch = self.state.observe(SimpleNamespace(sys_name=device_id, sys_path='/fake/other'))
            with self.assertRaises(OSError):
                self.receiver.transfer(epoch)
            self.assertIs(self.state.claims[TARGET.serial], self.receiver.epoch)
            self.state.retire(device_id)

    def test_two_docks_cannot_surrender_the_same_source_twice(self):
        entered, release = threading.Event(), threading.Event()
        self.source_unpublishing = lambda _service: self.block(entered, release)
        first = self.handover()
        try:
            self.assertTrue(entered.wait(2))
            second = '0003:1532:00A4.0003'
            with self.lock:
                self.collection.add(second, 'DOCK456', Mock())
                parent = self.collection[second].identity
            self.assert_error(self.manager.handover(parent, '/fake/' + second, self.receiver), errno.ESTALE)
            self.assertNotIn(second, self.manager._parents)
            self.assertEqual(self.service.unpublishes, 1)
        finally:
            release.set()
        self.assertEqual(first.result(3).serial, TARGET.serial)

    def test_slow_source_cleanup_does_not_block_an_unrelated_dock(self):
        entered, release = threading.Event(), threading.Event()
        self.source_cleaning = lambda _service: self.block(entered, release)
        self.discovery()
        self.discovery()
        first = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
        try:
            self.assertTrue(entered.wait(2))
            second = '0003:1532:00A4.0003'
            with self.lock:
                self.collection.add(second, 'DOCK456', Mock())
                parent = self.collection[second].identity
            target = DockTarget(18, 1, 'ANOTHER')
            self.discovery(target)
            self.discovery(target)
            other = self.manager.refresh(parent, '/fake/' + second)
            self.assertEqual(other.result(2).serial, 'ANOTHER')
            self.assertFalse(first.done())
            self.discovery()
            self.discovery()
        finally:
            release.set()
        self.assertEqual(first.result(3).serial, TARGET.serial)

    def test_shutdown_drains_surrendered_source_and_releases_claim_without_requery(self):
        entered, release, retired = threading.Event(), threading.Event(), threading.Event()
        self.source_unpublishing = lambda _service: self.block(entered, release)
        self.discovery()
        self.discovery()
        future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
        result, errors = [], []

        def close():
            try:
                result.append(self.manager.close())
            except BaseException as error:
                errors.append(error)
        closer = None
        try:
            self.assertTrue(entered.wait(2))
            original = self.controls[0].retire

            def retire():
                original()
                retired.set()
            self.controls[0].retire = retire
            closer = threading.Thread(target=close)
            closer.start()
            self.assertTrue(retired.wait(2))
            self.assertTrue(closer.is_alive())
            self.assertTrue(self.lock.acquire(timeout=1))
            self.lock.release()
        finally:
            release.set()
            if closer is not None:
                closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, [True])
        self.assert_error(future, errno.ECANCELED)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.bus, {})
        self.assertEqual(self.manager._parents, {})

    def test_enrollment_rejects_wrong_model_pending_retry_and_foreign_fence(self):
        for route_id in ('0003:1532:00E7.0002', '0003:1532:00A4.0002'):
            collection = DeviceCollection()
            state = DeviceLifecycle()
            service = Mock()
            epoch = state.observe(SimpleNamespace(sys_name=route_id, sys_path='/fake/other'))
            state.reserve_serial(epoch, 'MOUSE123', collection)
            collection.add(route_id, 'MOUSE123', service)
            epoch.published = True
            with self.assertRaises(ValueError):
                CooperativeReceiver(state, collection, collection['MOUSE123'].identity, epoch, service,
                                    ReceiverOperations(state), ConstructionResources())
        with self.assertRaises(ValueError):
            CooperativeReceiver(self.state, self.collection, self.receiver.identity, self.receiver.epoch, self.service,
                                ReceiverOperations(DeviceLifecycle()), ConstructionResources())
        self.state.pending_retries[RECEIVER] = (object(), Mock())
        try:
            self.assert_error(self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver), errno.ESTALE)
        finally:
            self.state.pending_retries.clear()
        self.assertEqual(self.io.calls, [])

    def test_normal_refresh_still_rejects_even_an_enrolled_receiver_collision(self):
        self.discovery()
        self.assert_error(self.manager.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
        self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.service.unpublishes, 0)

    def test_worker_creation_failure_does_not_surrender_source(self):
        for name in ('threading.Thread', 'threading.Thread.start'):
            with patch('openrazer_daemon.misc.dock_lifecycle.' + name, side_effect=RuntimeError('No worker')):
                future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
            with self.assertRaisesRegex(RuntimeError, 'No worker'):
                future.result(3)
            self.assertTrue(self.collection.is_current(self.receiver.identity))
            self.assertEqual(self.state.workers, set())
        self.assertEqual(self.io.calls, [])

    def test_cancelled_before_worker_start_does_not_surrender_source(self):
        with patch('openrazer_daemon.misc.dock_lifecycle.threading.Thread') as thread:
            future = self.manager.handover(self.parent, '/fake/' + PARENT, self.receiver)
            self.assertTrue(future.cancel())
            target = thread.call_args.kwargs['target']
            target()
            # Fake worker identity differs from the executing test thread.
            self.manager._workers.discard(thread.return_value)
            self.state.workers.discard(thread.return_value)
        self.assertTrue(self.collection.is_current(self.receiver.identity))
        self.assertEqual(self.io.calls, [])


class ReceiverOperationsTest(unittest.TestCase):
    def test_unbound_retired_and_rebound_operation_fences_fail_closed(self):
        state = DeviceLifecycle()
        fence = ReceiverOperations(state)
        with self.assertRaises(OSError):
            with fence.operation():
                pass
        fence.bind(lambda: True)
        with self.assertRaises(ValueError):
            fence.bind(lambda: True)
        with fence.operation():
            with fence.operation():
                self.assertEqual(fence._active, 2)
            fence.retire()
            with self.assertRaises(RuntimeError):
                fence.drain()
            with self.assertRaises(OSError):
                with fence.operation():
                    pass
        fence.drain()
        self.assertEqual(fence._active, 0)
        self.assertEqual(fence._threads, {})

    def test_operation_exception_balances_ownership(self):
        fence = ReceiverOperations(DeviceLifecycle())
        fence.bind(lambda: True)
        with self.assertRaisesRegex(RuntimeError, 'Source failure'):
            with fence.operation():
                raise RuntimeError('Source failure')
        fence.retire()
        fence.drain()
        self.assertEqual(fence._active, 0)
