# SPDX-License-Identifier: GPL-2.0-or-later

"""Held-claim reverse transfer with actual receiver APIs and scripted dock I/O."""

# Actual endpoint methods are installed dynamically.
# pylint: disable=no-member

from concurrent.futures import CancelledError
from contextlib import contextmanager
import errno
import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openrazer._fake_driver import FakeDevice
from daemon.tests import test_receiver_candidate as candidate_harness
from daemon.tests.test_dock_lifecycle import FakeChild
from daemon.tests.test_dock_transport import PARENT, TARGET, ScriptIO
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockControl, DockSetting
from openrazer_daemon.misc.receiver_candidate import CandidateNagaReceiver, CandidateReceiverRegistration
from openrazer_daemon.misc.receiver_lifecycle import ReceiverLifecycle


class DockReturnTest(unittest.TestCase):
    def setUp(self):
        candidate_harness.ReceiverCandidateTest.setUp(self)
        self.lock, self.owner_thread = self.state.lock, threading.get_ident()
        self.children, self.bus = [], {}
        self.constructing = self.publishing = self.unpublishing = lambda _service: None
        self.receiver_publishing = lambda _service: None
        self.receiver_unpublish_error = False
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.parent = self.collection[PARENT].identity
        self.io = ScriptIO(self)
        self.docks = DockLifecycle(self.state, self.collection, self.factory, control_factory=self.control_factory, logger=Mock())
        self.receivers = ReceiverLifecycle(self.state, self.collection, logger=Mock())
        test = self

        def publish_service(service):
            test.publish_receiver(service)

        def unpublish_service(service):
            test.unpublish_receiver(service)
        publish = patch.object(DBusService, '_publish_dbus', publish_service)
        unpublish = patch.object(DBusService, '_unpublish_dbus', unpublish_service)
        publish.start()
        unpublish.start()
        self.addCleanup(publish.stop)
        self.addCleanup(unpublish.stop)
        for _ in range(2):
            self.discovery()
        self.identity = self.docks.refresh(self.parent, '/fake/' + PARENT).result(4)
        self.child = self.docks._parents[PARENT].child
        self.io.calls.clear()

    def outside_lock(self):
        self.assertFalse(self.lock._is_owned())
        self.assertNotEqual(threading.get_ident(), self.owner_thread)

    def control_factory(self, *args):
        self.outside_lock()
        return DockControl(*args, io=self.io)

    def factory(self, session, ready):
        self.outside_lock()
        service = FakeChild(self, session, ready)
        self.children.append(service)
        return service

    def publish_receiver(self, service):
        self.outside_lock()
        self.assertNotIn(service.serial, self.bus, 'Receiver published before dock unpublication')
        self.bus[service.serial] = service
        self.receiver_publishing(service)

    def unpublish_receiver(self, service):
        self.outside_lock()
        if self.receiver_unpublish_error:
            raise OSError(errno.EIO, 'Receiver detach failed')
        if self.bus.get(service.serial) is service:
            del self.bus[service.serial]

    def cleanup(self):
        if hasattr(self, 'docks'):
            self.constructing = self.publishing = self.unpublishing = self.receiver_publishing = lambda _service: None
            self.receiver_unpublish_error = False
            for service in self.children:
                service.unpublish_error = False
            results, errors = [], []

            def close():
                try:
                    results.extend((self.receivers.close(), self.docks.close()))
                except BaseException as error:
                    errors.append(error)
            worker = threading.Thread(target=close)
            worker.start()
            worker.join(5)
            self.assertFalse(worker.is_alive(), 'Joint shutdown did not drain')
            self.assertEqual(errors, [])
            self.assertEqual(results, [True, True])
            self.assertEqual(list(self.io.script), [])
            self.assertEqual(self.state.quarantined, {})
            self.assertEqual(self.bus, {})
        candidate_harness.ReceiverCandidateTest.cleanup(self)

    def discovery(self):
        self.io.up()
        self.io.step('read', 'mouse_identity', TARGET.header() + b'\n')
        self.io.up()

    def returning(self, identity=None, epoch=None, **kwargs):
        return self.docks.return_to_receiver(identity or self.identity, self.receivers, epoch or self.epoch, **{**self.kwargs, **kwargs})

    def error(self, future, code):
        with self.assertRaises(OSError) as raised:
            future.result(4)
        self.assertEqual(raised.exception.errno, code)

    @staticmethod
    def block(entered, release):
        entered.set()
        if not release.wait(4):
            raise RuntimeError('Missing reverse barrier release')

    def test_actual_receiver_uses_transferred_claim_after_query_free_source_drain(self):
        intent = self.docks.settings.request('NAGA123', DockSetting.POLL_RATE, (8000,))
        with patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            identity = self.returning().result(4)
        owner = self.receivers.owner(identity)
        self.assertIs(self.collection['NAGA123'].identity, identity)
        self.assertGreater(identity.generation, self.identity.generation)
        self.assertEqual(identity.route.device_id, self.epoch.device_id)
        self.assertIs(self.state.claims['NAGA123'], self.epoch)
        self.assertEqual(self.child.epoch.serial, '')
        self.assertTrue(self.child.retired)
        self.assertEqual(self.child._construction_resources.callbacks, [])
        self.assertIs(self.bus['NAGA123'], owner.service)
        self.assertEqual(owner.service.getDeviceMode(), '3:0')
        self.assertEqual(owner.service.getDPI(), [800, 800])
        self.assertEqual(owner.service.getPollRate(), 500)
        self.assertFalse(hasattr(owner.service, 'getTransportInfo'))
        self.assertIs(self.docks.settings.requested('NAGA123', DockSetting.POLL_RATE), intent)
        self.assertEqual(self.io.calls, [], 'Reverse path queried or wrote the dock')

    def test_wrong_or_unready_receiver_never_surrenders_source_or_writes_mode(self):
        for serial, code in [('OTHER\n', errno.ESTALE), ('', errno.EAGAIN), ('lowercase\n', errno.EAGAIN)]:
            self.fake.set('device_serial', serial)
            epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            self.error(self.returning(epoch=epoch), code)
            self.assertTrue(self.collection.is_current(self.identity))
            self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
            self.assertFalse(self.child.retired)
            self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_exact_source_and_shared_managers_are_required_before_any_io(self):
        clone = DeviceIdentity(self.identity.route, self.identity.serial, self.identity.generation)
        self.error(self.returning(identity=clone), errno.ESTALE)
        for source, receiver in [(None, self.receivers), (self.identity, Mock())]:
            with self.assertRaises(ValueError):
                self.docks.return_to_receiver(source, receiver, self.epoch, **self.kwargs).result(3)
        self.assertEqual(self.io.calls, [])
        self.assertFalse(self.receivers.owns(self.epoch))

    def test_gate_order_is_dock_then_receiver_in_every_transfer_phase(self):
        original = self.state.gate
        visits, local = [], threading.local()

        @contextmanager
        def checked(name):
            stack = getattr(local, 'stack', [])
            if threading.current_thread().name == 'razer-dock-return':
                self.assertFalse(self.lock._is_owned())
                self.assertFalse(stack and stack[-1] == self.epoch.device_id and name.endswith('/slot1'))
                visits.append(name)
            with original(name):
                local.stack = [*stack, name]
                try:
                    yield
                finally:
                    local.stack = stack
        with patch.object(self.state, 'gate', checked):
            self.returning().result(4)
        self.assertEqual(visits, [PARENT + '/slot1', self.epoch.device_id] * 2)

    def held_source_callback(self):
        reading, release_read, entered, release_callback = (threading.Event() for _ in range(4))
        errors = []

        def read(_payload):
            self.block(reading, release_read)
            return TARGET.header() + b':1000\n'

        def callback(_future):
            try:
                self.block(entered, release_callback)
            except BaseException as error:
                errors.append(error)
        self.io.up()
        self.io.step('read', 'mouse_poll_rate', read)
        self.io.up()
        future = self.docks.read_setting(self.identity, DockSetting.POLL_RATE)
        future.add_done_callback(callback)
        self.assertTrue(reading.wait(2))
        release_read.set()
        self.assertTrue(entered.wait(2))
        return future, release_callback, errors

    def test_admitted_callback_drains_without_either_gate_and_claim_has_no_gap(self):
        _reading, release, errors = self.held_source_callback()
        retired = threading.Event()
        original = self.docks._retire_child

        def retire(entry):
            original(entry)
            retired.set()
        with patch.object(self.docks, '_retire_child', retire):
            future = self.returning()
            try:
                self.assertTrue(retired.wait(2))
                self.assertFalse(future.done())
                self.assertNotIn('NAGA123', self.collection)
                self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
                self.assertIs(self.bus['NAGA123'], self.child.service)
                self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
                for key in (PARENT + '/slot1', self.epoch.device_id):
                    gate = self.state.gate(key)
                    self.assertTrue(gate.acquire(timeout=1), 'Reverse drain held a route gate')
                    gate.release()
                competitor = self.state.observe(SimpleNamespace(sys_name='competitor', sys_path='/fake/competitor'))
                with self.assertRaises(OSError) as collision:
                    self.state.reserve_serial(competitor, 'NAGA123', self.collection)
                self.assertEqual(collision.exception.errno, errno.EBUSY)
                self.error(self.docks.refresh(self.parent, '/fake/' + PARENT), errno.EBUSY)
                self.error(self.receivers.register(self.epoch, **self.kwargs), errno.EBUSY)
            finally:
                release.set()
            self.assertIsNotNone(future.result(4))
        self.assertEqual(errors, [])

    def test_queued_setting_is_fenced_and_can_drain_before_receiver_mode_writes(self):
        entered, release = threading.Event(), threading.Event()
        prepare = CandidateReceiverRegistration.prepare_return

        def held(registration, serial, **kwargs):
            prepare(registration, serial, **kwargs)
            self.block(entered, release)
        with patch.object(CandidateReceiverRegistration, 'prepare_return', held):
            future = self.returning()
            try:
                self.assertTrue(entered.wait(2))
                stale = self.docks.read_setting(self.identity, DockSetting.POLL_RATE)
            finally:
                release.set()
            self.error(stale, errno.ESTALE)
            self.assertIsNotNone(future.result(4))
        self.assertEqual(self.io.calls, [])
        self.assertEqual(self.child.setting_jobs, 0)
        self.assertTrue(self.child.jobs_drained.is_set())

    def test_source_callback_cannot_wait_for_its_own_reverse_handover(self):
        entered, release = threading.Event(), threading.Event()
        errors, callbacks = [], []

        def read(_data):
            self.block(entered, release)
            return TARGET.header() + b':1000\n'

        def callback(_future):
            try:
                with self.assertRaises(RuntimeError):
                    self.returning().result(2)
                callbacks.append(True)
            except BaseException as error:
                errors.append(error)
        self.io.up()
        self.io.step('read', 'mouse_poll_rate', read)
        self.io.up()
        future = self.docks.read_setting(self.identity, DockSetting.POLL_RATE)
        future.add_done_callback(callback)
        self.assertTrue(entered.wait(2))
        release.set()
        future.result(3)
        self.assertTrue(self.child.jobs_drained.wait(2))
        self.assertEqual(errors, [])
        self.assertEqual(callbacks, [True])
        self.assertTrue(self.collection.is_current(self.identity))

    def test_queued_cancellation_does_no_receiver_construction_or_source_surrender(self):
        with patch.object(CandidateReceiverRegistration, 'prepare_return', side_effect=AssertionError('Canceled query')):
            with self.state.gate(PARENT + '/slot1'):
                future = self.returning()
                self.assertTrue(future.cancel())
            with self.assertRaises(CancelledError):
                future.result(3)
            self.assertTrue(self.receivers.close())
        self.assertTrue(self.collection.is_current(self.identity))
        self.assertIs(self.state.claims['NAGA123'], self.child.epoch)

    def test_parent_detach_before_surrender_preserves_no_stale_destination_work(self):
        entered, release = threading.Event(), threading.Event()
        prepare = CandidateReceiverRegistration.prepare_return

        def held(registration, serial, **kwargs):
            self.block(entered, release)
            return prepare(registration, serial, **kwargs)
        with patch.object(CandidateReceiverRegistration, 'prepare_return', held):
            future = self.returning()
            try:
                self.assertTrue(entered.wait(2))
                detached = self.docks.detach(self.parent)
                self.assertFalse(detached.done())
            finally:
                release.set()
            self.error(future, errno.ECANCELED)
            detached.result(4)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
        self.assertEqual(self.state.claims, {})

    def test_destination_retirement_after_surrender_waits_callback_without_republishing_source(self):
        _reading, release, errors = self.held_source_callback()
        retired = threading.Event()
        original = self.docks._retire_child

        def retire(entry):
            original(entry)
            retired.set()
        with patch.object(self.docks, '_retire_child', retire):
            future = self.returning()
            try:
                self.assertTrue(retired.wait(2))
                detached = self.receivers.detach(self.epoch)
                self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
                self.assertFalse(future.done())
            finally:
                release.set()
            self.error(future, errno.ECANCELED)
            detached.result(4)
        self.assertEqual(errors, [])
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_changed_destination_after_source_cleanup_does_not_write_or_restore(self):
        self.unpublishing = lambda _service: self.fake.set('device_serial', 'OTHER\n')
        self.error(self.returning(), errno.ESTALE)
        self.assertFalse(self.collection.is_current(self.identity))
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
        self.assertEqual(self.io.calls, [])

    def test_source_unpublish_failure_holds_quarantined_claim_and_never_starts_receiver(self):
        self.child.service.unpublish_error = True
        self.error(self.returning(), errno.EBUSY)
        self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
        self.assertIs(self.state.quarantined[self.child.epoch], self.child)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
        self.assertIs(self.bus['NAGA123'], self.child.service)
        self.assertFalse(self.receivers.owns(self.epoch))
        self.child.service.unpublish_error = False
        self.docks.detach(self.parent).result(4)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.io.calls, [])

    def test_destination_partial_publication_failure_releases_only_its_transferred_claim(self):
        def fail(_service):
            raise OSError(errno.EIO, 'Partial receiver publication')
        self.receiver_publishing = fail
        self.error(self.returning(), errno.EIO)
        self.assertEqual(self.bus, {})
        self.assertEqual(self.state.claims, {})
        self.assertFalse(self.collection.is_current(self.identity))
        self.assertEqual(self.io.calls, [])

    def test_destination_raw_constructor_quarantine_leaves_source_live_and_owned(self):
        original = CandidateNagaReceiver._close_receiver_directory
        fail, descriptors = [True], []

        def close(service):
            if fail[0]:
                descriptors.append(service._receiver_directory)
                raise OSError(errno.EBUSY, 'Held receiver pin')
            original(service)
        self.fake.set('device_serial', '')
        with patch.object(CandidateNagaReceiver, '_close_receiver_directory', close):
            try:
                self.error(self.returning(), errno.EAGAIN)
                self.assertEqual(len(descriptors), 1)
                os.fstat(descriptors[0])
                self.assertTrue(self.collection.is_current(self.identity))
                self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
                self.assertIn(self.epoch, self.state.quarantined)
            finally:
                fail[0] = False
            self.receivers.detach(self.epoch).result(4)
        self.assertEqual(self.state.quarantined, {})
        self.assertIs(self.state.claims['NAGA123'], self.child.epoch)

    def test_reverse_worker_construction_and_start_failures_balance_both_managers(self):
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.dock_return.threading.' + name, side_effect=RuntimeError('No reverse worker')):
                with self.assertRaisesRegex(RuntimeError, 'No reverse worker'):
                    self.returning().result(3)
            self.assertTrue(self.state.current(self.epoch))
            self.assertFalse(self.receivers.owns(self.epoch))
            self.assertIsNone(self.docks._parents[PARENT].returning)
            self.assertTrue(self.collection.is_current(self.identity))
        self.assertIsNotNone(self.returning().result(4))

    def test_round_trip_prunes_only_the_fully_drained_former_receiver_owner(self):
        first = self.returning().result(4)
        owner = self.receivers.owner(first)
        for _ in range(4):
            self.discovery()
        docked = self.docks.handover(self.parent, '/fake/' + PARENT, owner).result(4)
        self.assertTrue(owner.drained)
        self.assertTrue(self.receivers.owns(owner.epoch))
        epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        returned = self.returning(identity=docked, epoch=epoch).result(4)
        self.assertFalse(self.receivers.owns(owner.epoch))
        self.assertIs(self.state.claims['NAGA123'], epoch)
        self.assertGreater(returned.generation, docked.generation)

    def test_destination_route_collision_during_preparation_preserves_source(self):
        original = CandidateReceiverRegistration.prepare_return
        replacements = []

        def prepare(registration, serial, **kwargs):
            original(registration, serial, **kwargs)
            with self.state.lock:
                self.collection.add(self.epoch.device_id, 'FOREIGN', Mock())
                replacements.append(self.collection['FOREIGN'].identity)
        with patch.object(CandidateReceiverRegistration, 'prepare_return', prepare):
            self.error(self.returning(), errno.ESTALE)
        self.assertTrue(self.collection.is_current(self.identity), 'Destination collision surrendered a still-valid source')
        self.assertTrue(self.collection.is_current(replacements[0]))
        self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_newer_destination_epoch_and_record_survive_pre_surrender_cancellation(self):
        original = CandidateReceiverRegistration.prepare_return
        replacements = []

        def prepare(registration, serial, **kwargs):
            original(registration, serial, **kwargs)
            with self.state.lock:
                self.state.retire(self.epoch.device_id)
                epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
                self.collection.add(epoch.device_id, 'FOREIGN', Mock())
                replacements.append((epoch, self.collection['FOREIGN'].identity))
        with patch.object(CandidateReceiverRegistration, 'prepare_return', prepare):
            self.error(self.returning(), errno.ECANCELED)
        self.assertTrue(self.state.current(replacements[0][0]))
        self.assertTrue(self.collection.is_current(replacements[0][1]))
        self.assertTrue(self.collection.is_current(self.identity))

    def test_serial_change_before_surrender_leaves_source_ready_and_mode_untouched(self):
        original = CandidateReceiverRegistration.prepare_return

        def prepare(registration, serial, **kwargs):
            original(registration, serial, **kwargs)
            self.fake.set('device_serial', 'OTHER\n')
        with patch.object(CandidateReceiverRegistration, 'prepare_return', prepare):
            self.error(self.returning(), errno.ESTALE)
        self.assertTrue(self.collection.is_current(self.identity))
        self.assertIs(self.bus['NAGA123'], self.child.service)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_serial_string_alone_cannot_publish_a_prepared_receiver(self):
        errors = []
        registration = CandidateReceiverRegistration.deferred(self.state, self.collection, self.epoch)

        def prepare():
            try:
                with self.state.gate(self.epoch.device_id):
                    registration.prepare_return('NAGA123', **self.kwargs)
                    with self.assertRaises(OSError) as raised:
                        registration.publish_prepared()
                    self.assertEqual(raised.exception.errno, errno.ESTALE)
                    registration.retire()
                    self.assertTrue(registration.drain())
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=prepare)
        worker.start()
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(self.collection.is_current(self.identity))
        self.assertIs(self.state.claims['NAGA123'], self.child.epoch)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_prepared_pin_never_follows_a_reused_receiver_pathname(self):
        retired = self.path.with_name('retired-receiver')
        replacements = []

        def replace(_service):
            self.path.rename(retired)
            replacement = FakeDevice('razernagav3prowireless', serial='OTHER\n', tmp_dir=str(self.path.parent))
            replacement.set('dpi', '999:999')
            replacements.append(replacement)
        self.unpublishing = replace
        try:
            identity = self.returning().result(4)
            self.assertEqual(self.receivers.owner(identity).service.getDPI(), [800, 800])
            self.assertEqual(replacements[0].get('device_mode', binary=True), b'\x00\x00')
            self.assertEqual(replacements[0].get('dpi'), '999:999')
        finally:
            if replacements:
                replacements[0].close()
            if retired.exists():
                retired.rename(self.path)
            self.unpublishing = lambda _service: None

    def test_parent_retirement_during_mode_io_fences_late_write_and_drains_both_sides(self):
        entered, release = threading.Event(), threading.Event()
        original = CandidateNagaReceiver.get_driver_path

        def path(service, name):
            if name == 'device_mode':
                self.block(entered, release)
            return original(service, name)
        with patch.object(CandidateNagaReceiver, 'get_driver_path', path):
            future = self.returning()
            try:
                self.assertTrue(entered.wait(2))
                self.assertIs(self.state.claims['NAGA123'], self.epoch)
                detached = self.docks.detach(self.parent)
                self.assertFalse(detached.done())
            finally:
                release.set()
            self.error(future, errno.ESTALE)
            detached.result(4)
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.bus, {})

    def test_future_callbacks_are_owned_by_both_managers_and_return_is_parent_independent(self):
        publishing, release_publish, entered, release_callback = (threading.Event() for _ in range(4))
        errors = []
        self.receiver_publishing = lambda _service: self.block(publishing, release_publish)

        def callback(_future):
            try:
                self.assertFalse(self.lock._is_owned())
                self.assertIn(threading.current_thread(), self.docks._workers)
                self.assertIn(threading.current_thread(), self.receivers._workers)
                for manager in (self.docks, self.receivers):
                    with self.assertRaises(RuntimeError):
                        manager.close()
                self.block(entered, release_callback)
            except BaseException as error:
                errors.append(error)
        future = self.returning()
        future.add_done_callback(callback)
        try:
            self.assertTrue(publishing.wait(2))
            release_publish.set()
            self.assertTrue(entered.wait(2))
            identity = future.result(3)
            self.docks.detach(self.parent).result(4)
            self.assertIs(self.receivers.owner(identity).identity, identity)
            self.assertTrue(self.collection.is_current(identity))
        finally:
            release_publish.set()
            release_callback.set()
        self.assertEqual(errors, [])

    def shutdown_during_source_drain(self, receiver_shutdown):
        _reading, release, errors = self.held_source_callback()
        retired = threading.Event()
        original = self.docks._retire_child

        def retire(entry):
            original(entry)
            retired.set()
        results, closing_errors = [], []
        manager = self.receivers if receiver_shutdown else self.docks

        def close():
            try:
                results.append(manager.close())
            except BaseException as error:
                closing_errors.append(error)
        worker = threading.Thread(target=close)
        with patch.object(self.docks, '_retire_child', retire):
            future = self.returning()
            try:
                self.assertTrue(retired.wait(2))
                if receiver_shutdown:
                    self.receivers.begin_close()
                context = self.docks._parents[PARENT].returning
                worker.start()
                self.assertTrue(context.cancelled.wait(2))
                self.assertFalse(future.done())
                self.assertTrue(self.lock.acquire(timeout=1))
                self.lock.release()
            finally:
                release.set()
                if worker.ident is not None:
                    worker.join(5)
            self.error(future, errno.ECANCELED)
        self.assertFalse(worker.is_alive())
        self.assertEqual(closing_errors, [])
        self.assertEqual(errors, [])
        self.assertEqual(results, [True])
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')

    def test_receiver_shutdown_during_source_callback_drain_has_no_gate_deadlock(self):
        self.shutdown_during_source_drain(True)

    def test_dock_shutdown_during_source_callback_drain_has_no_gate_deadlock(self):
        self.shutdown_during_source_drain(False)

    def test_destination_cleanup_failure_retains_transferred_claim_in_its_owner(self):
        def fail(_service):
            raise OSError(errno.EIO, 'Partial receiver publication')
        self.receiver_publishing = fail
        self.receiver_unpublish_error = True
        try:
            self.error(self.returning(), errno.EIO)
            self.assertTrue(self.receivers.owns(self.epoch))
            self.assertIs(self.state.claims['NAGA123'], self.epoch)
            self.assertIn(self.epoch, self.state.quarantined)
            self.assertEqual(self.child.epoch.serial, '')
        finally:
            self.receiver_unpublish_error = False
        self.receivers.detach(self.epoch).result(4)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.state.quarantined, {})

    def test_existing_receiver_record_is_not_evicted_by_reverse_handover(self):
        foreign = Mock()
        self.collection.add(self.epoch.device_id, 'FOREIGN', foreign)
        identity = self.collection['FOREIGN'].identity
        self.error(self.returning(), errno.EBUSY)
        self.assertTrue(self.collection.is_current(identity))
        self.assertTrue(self.collection.is_current(self.identity))
        foreign.close.assert_not_called()
        self.assertFalse(self.receivers.owns(self.epoch))

    def test_stale_queued_source_is_rejected_before_any_destination_construction(self):
        with patch.object(CandidateReceiverRegistration, 'prepare_return', side_effect=AssertionError('Stale source queried receiver')):
            with self.state.gate(PARENT + '/slot1'):
                future = self.returning()
                with self.state.lock:
                    self.state.retire(self.child.epoch.device_id)
                    newer = self.state.observe(SimpleNamespace(sys_name=self.child.epoch.device_id, sys_path='/foreign'))
                    del self.collection[self.identity.route.device_id]
                    self.collection.add(newer.device_id, 'FOREIGN', Mock())
                    identity = self.collection['FOREIGN'].identity
            self.error(future, errno.ESTALE)
        self.assertTrue(self.state.current(newer))
        self.assertTrue(self.collection.is_current(identity))
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x00\x00')
