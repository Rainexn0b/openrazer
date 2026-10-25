# SPDX-License-Identifier: GPL-2.0-or-later

"""Real physical dock APIs with owned pins/admissions; temporary driver files only."""

# Endpoint methods are installed dynamically.
# pylint: disable=no-member

import configparser
import errno
import inspect
import os
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dbus

from openrazer._fake_driver import FakeDevice
from openrazer_daemon import hardware
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.hardware.accessory import RazerMouseDockPro
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, construct_device
from openrazer_daemon.misc.dock_candidate import CandidateDockRegistration, CandidateMouseDockPro
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.receiver_handover import CooperativeReceiver


class DockCandidateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dock-candidate-')
        self.addCleanup(temporary.cleanup)
        self.fake = FakeDevice('razermousedockpro', serial='DOCK123\n', tmp_dir=temporary.name)
        self.addCleanup(self.fake.close)
        self.path = Path(self.fake._tmp_dir)
        self.config = configparser.ConfigParser()
        self.config['Startup'] = {'restore_persistence': 'true', 'persistence_dual_boot_quirk': 'true'}
        self.persistence = configparser.ConfigParser()
        self.persistence.status = {'changed': False}
        self.state, self.collection = DeviceLifecycle(), DeviceCollection()
        self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        self.kwargs = dict(device_path=str(self.path), device_number=0, config=self.config, persistence=self.persistence,
                           testing=True, additional_interfaces=[], additional_methods=[], unknown_serial_counter={})
        self.registrations, self.services = [], []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for registration in self.registrations:
            self.assertTrue(registration.close())
        for service in self.services:
            service.close()
        for worker in list(self.state.workers):
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.quarantined, {})
        self.assertEqual(self.state.claims, {})

    def construct(self):
        service = construct_device(CandidateMouseDockPro, epoch=self.epoch, dock_state=self.state, dock_epoch=self.epoch, **self.kwargs)
        self.services.append(service)
        return service

    def allocate(self, epoch=None):
        registration = CandidateDockRegistration(self.state, self.collection, epoch or self.epoch)
        self.registrations.append(registration)
        return registration

    def register(self):
        registration = self.allocate()
        with patch.object(DBusService, '_publish_dbus'):
            with self.state.gate(self.epoch.device_id):
                registration.execute(**self.kwargs)
        return registration

    def dispatcher(self, service):
        callbacks = queue.Queue()
        service._dock_rpc.idle_add = callbacks.put
        return callbacks

    def join_rpcs(self):
        with self.state.lock:
            workers = [worker for worker in self.state.workers if worker.name == 'razer-dock-rpc']
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    @staticmethod
    def block(entered, release):
        entered.set()
        if not release.wait(4):
            raise RuntimeError('Missing dock barrier release')

    def test_owner_allocation_is_io_free_and_single_use(self):
        with patch('os.open', side_effect=AssertionError('Allocation I/O')), patch.object(RazerMouseDockPro, 'match', side_effect=AssertionError('Allocation match')):
            registration = self.allocate()
        self.assertIsNone(registration.service)
        self.assertEqual(self.state.claims, {})
        registration.retire()
        with self.assertRaises(OSError):
            registration.execute(**self.kwargs)

    def test_candidate_is_non_registry_and_has_no_receiver_owner_or_child_endpoints(self):
        profiles = hardware.get_device_classes()
        self.assertEqual(len(profiles), 276)
        self.assertNotIn(CandidateMouseDockPro, profiles)
        registration = self.register()
        self.assertNotIsInstance(registration, CooperativeReceiver)
        service = registration.service
        self.assertEqual(service.getVidPid(), [0x1532, 0x00A4])
        for name in ('getTransportInfo', 'getDPI', 'getPollRate', 'getSupportedPollRates', 'getBattery'):
            self.assertFalse(hasattr(service, name), name)
        docks = DockLifecycle(self.state, self.collection, Mock())
        with self.assertRaises(ValueError):
            docks.handover(registration.identity, self.path, registration).result(2)
        with self.assertRaises(ValueError):
            docks.return_to_receiver(registration.identity, registration, self.epoch).result(2)
        self.assertTrue(docks.close())

    def test_construction_and_default_activation_never_restore_or_write_mode(self):
        before = {name: (self.path / name).read_bytes() for name in self.fake.endpoints}
        service = self.construct()
        self.assertEqual(service._dock_stage, 'unbound')
        self.assertEqual(list(service.locations), [])
        self.assertIsNone(service._battery_manager)
        self.assertFalse(hasattr(service, '_mouse_monitor'))
        self.assertEqual({name: (self.path / name).read_bytes() for name in self.fake.endpoints}, before)
        with self.assertRaises(OSError):
            service.getSerial()
        service.close()
        registration = self.register()
        self.assertEqual(registration.service.getSerial(), 'DOCK123')
        self.assertEqual({name: (self.path / name).read_bytes() for name in self.fake.endpoints}, before)
        self.assertIsNone(registration.service._construction_guard)
        self.assertIs(self.state.claims['DOCK123'], self.epoch)

    def test_dynamic_endpoints_keep_signatures_and_write_only_physical_lighting(self):
        service = self.register().service
        key = next(key for key in service._dbus_class_table if key.endswith('.CandidateMouseDockPro'))
        methods = [method for interface, members in service._dbus_class_table[key].items() if interface.startswith('razer.') for method in members.values()]
        self.assertGreater(len(methods), 25)
        for method in methods:
            self.assertTrue(hasattr(method, '__wrapped__'), method.__name__)
            self.assertEqual(inspect.signature(method), inspect.signature(method.__wrapped__))
        mouse_before = {name: self.fake.get(name, binary=True) for name in self.fake.endpoints if name.startswith('mouse_')}
        service.setBrightness(50)
        self.assertEqual(service.getBrightness(), 50.0)
        service.setStatic(1, 2, 3)
        self.assertEqual(self.fake.get('matrix_effect_static', binary=True), b'\x01\x02\x03')
        self.assertEqual({name: self.fake.get(name, binary=True) for name in mouse_before}, mouse_before)

    def test_all_physical_profile_classes_and_endpoint_tables_remain_unchanged(self):
        profiles = hardware.get_device_classes()
        before = {profile: (dict(vars(profile)), {interface: dict(methods) for interface, methods in profile._dbus_class_table[profile.__module__ + '.' + profile.__name__].items()}) for profile in profiles}
        self.register()
        for profile, (attributes, methods) in before.items():
            self.assertEqual(dict(vars(profile)), attributes)
            self.assertEqual(profile._dbus_class_table[profile.__module__ + '.' + profile.__name__], methods)

    def test_strict_serial_never_falls_back_to_generated_authorization(self):
        for serial in ('', 'UNKNOWN_BAD\n', 'lowercase\n', 'A' * 23 + '\n', 'DOCK123', 'DOCK123\n\n'):
            with self.subTest(serial=serial):
                self.fake.set('device_serial', serial)
                with self.assertRaises(OSError):
                    self.construct()
                self.assertEqual(self.state.claims, {})

    def test_serial_attribute_symlink_is_rejected(self):
        path = self.path / 'device_serial'
        os.chmod(self.path, 0o755)
        target = self.path.parent / 'serial'
        target.write_text('DOCK123\n')
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(OSError) as raised:
            self.construct()
        self.assertEqual(raised.exception.errno, errno.ELOOP)

    def test_device_type_absence_or_foreign_path_cannot_register(self):
        registration = self.allocate()
        with patch.object(RazerMouseDockPro, 'match', return_value=False):
            with self.assertRaises(OSError) as raised:
                registration.execute(**self.kwargs)
        self.assertEqual(raised.exception.errno, errno.ENODEV)
        self.assertEqual(self.collection.serials(), [])
        epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        with self.assertRaises(OSError):
            self.allocate(epoch).execute(**{**self.kwargs, 'device_path': '/foreign'})

    def test_optional_driver_mode_is_deferred_verified_and_never_reset_by_close(self):
        self.config['Device:DOCK123'] = {'driver_mode': 'true'}
        service = self.construct()
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\0\0')
        service.close()
        registration = self.register()
        self.assertEqual(registration.service.getDeviceMode(), '3:0')
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x03\0')
        registration.close()
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x03\0')

    def test_failed_mode_verification_rolls_back_without_legacy_close(self):
        self.config['Device:DOCK123'] = {'driver_mode': 'true'}
        with patch.object(CandidateMouseDockPro, 'get_device_mode', lambda self: '0:0'), patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            with self.assertRaises(OSError) as raised:
                self.register()
        self.assertEqual(raised.exception.errno, errno.EAGAIN)
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_changed_serial_before_activation_never_writes_mode_or_publishes(self):
        self.config['Device:DOCK123'] = {'driver_mode': 'true'}
        original = CandidateMouseDockPro.activate_dock

        def activate(service):
            self.fake.set('device_serial', 'OTHER\n')
            original(service)
        with patch.object(CandidateMouseDockPro, 'activate_dock', activate), patch.object(DBusService, '_publish_dbus') as publish:
            with self.assertRaises(OSError) as raised:
                self.allocate().execute(**self.kwargs)
        self.assertEqual(raised.exception.errno, errno.ESTALE)
        publish.assert_not_called()
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\0\0')

    def test_query_free_retirement_close_and_pin_release(self):
        registration = self.register()
        descriptor = registration.service._dock_directory
        with patch('builtins.open', side_effect=AssertionError('Cleanup query')), patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            registration.retire()
            self.assertTrue(registration.drain())
            registration.service.close()
        with self.assertRaises(OSError) as raised:
            os.fstat(descriptor)
        self.assertEqual(raised.exception.errno, errno.EBADF)

    def test_retirement_is_immediate_while_mode_mutex_is_held_and_late_work_fails(self):
        registration = self.register()
        service = registration.service
        retired = threading.Event()
        with service._device_mode_lock:
            worker = threading.Thread(target=lambda: (registration.retire(), retired.set()))
            worker.start()
            self.assertTrue(retired.wait(2))
        worker.join(3)
        for callback, args in ((service.get_driver_path, ('matrix_brightness',)), (service.setBrightness, (25,)), (service.get_device_mode, ()), (service.set_device_mode, (3, 0))):
            with self.assertRaises(OSError):
                callback(*args)
        service.notify(('effect', object(), 'setSpectrum'))

    def test_pinned_operations_do_not_follow_reused_physical_pathname(self):
        service = self.register().service
        retired = self.path.with_name('retired-dock')
        self.path.rename(retired)
        replacement = None
        try:
            replacement = FakeDevice('razermousedockpro', serial='OTHER\n', tmp_dir=str(self.path.parent))
            service.setBrightness(25)
            self.assertEqual(service.getBrightness(), 25.0)
            self.assertEqual(replacement.get('matrix_brightness'), '0')
            self.assertEqual(service.getSerial(), 'DOCK123')
        finally:
            if replacement is not None:
                replacement.close()
            retired.rename(self.path)

    def test_stale_owner_cleanup_preserves_new_epoch_record_and_claim(self):
        registration = self.register()
        old = registration.identity
        with self.state.lock:
            self.state.retire(old.route.device_id)
            epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            del self.collection[old.route.device_id]
            self.state.claims['FOREIGN'] = epoch
            epoch.serial = 'FOREIGN'
            self.collection.add(old.route.device_id, 'FOREIGN', Mock())
            newer = self.collection['FOREIGN'].identity
        registration.close()
        self.assertTrue(self.collection.is_current(newer))
        self.assertTrue(self.state.current(epoch))
        self.assertIs(self.state.claims['FOREIGN'], epoch)
        self.state.release_claim(epoch)

    def test_serial_collision_preserves_existing_owner_without_mode_io(self):
        foreign = Mock()
        self.collection.add('foreign', 'DOCK123', foreign)
        with self.assertRaises(OSError) as raised:
            self.register()
        self.assertEqual(raised.exception.errno, errno.EBUSY)
        self.assertIs(self.collection['DOCK123'].dbus, foreign)
        foreign.close.assert_not_called()
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\0\0')

    def test_rpc_signature_shapes_and_queue_bound_include_queued_replies(self):
        service = self.register().service
        callbacks = self.dispatcher(service)
        for name, args in (('getSerial', ()), ('getVidPid', ()), ('getBrightness', ()), ('setBrightness', (50,))):
            method = getattr(service, name)
            expected = method(*args)
            reply, failure = Mock(), Mock()
            method(*args, reply=reply, failure=failure)
            callbacks.get(timeout=2)()
            self.join_rpcs()
            if method._dbus_out_signature:
                reply.assert_called_once_with(expected)
            else:
                reply.assert_called_once_with()
            failure.assert_not_called()
        for _ in range(16):
            service.getSerial(reply=Mock(), failure=Mock())
            callbacks.get(timeout=2)
        with self.assertRaises(dbus.DBusException) as raised:
            service.getSerial(reply=Mock(), failure=Mock())
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.Busy')
        self.assertEqual(service._dock_rpc.jobs, 16)

    def test_queued_glib_reply_cancels_without_waiting_for_the_main_loop(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        reply, failure = Mock(), Mock()
        service.getSerial(reply=reply, failure=failure)
        emit = callbacks.get(timeout=2)
        registration.close()
        self.join_rpcs()
        self.assertEqual(service._dock_rpc.jobs, 0)
        self.assertEqual(service._dock_rpc.replies, {})
        emit()
        reply.assert_not_called()
        self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.NotReady')

    def test_rpc_thread_creation_and_start_failures_balance_ownership(self):
        service = self.register().service
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.candidate_rpc.threading.' + name, side_effect=RuntimeError('No RPC worker')):
                with self.assertRaisesRegex(RuntimeError, 'No RPC worker'):
                    service.getSerial(reply=Mock(), failure=Mock())
            self.assertEqual(service._dock_rpc.jobs, 0)
            self.assertEqual(service._dock_rpc.replies, {})
            self.assertTrue(service._dock_rpc.drained.is_set())

    def test_rpc_keeps_pin_until_admitted_open_and_write_have_finished(self):
        registration = self.register()
        service = registration.service
        descriptor = service._dock_directory
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        callbacks = self.dispatcher(service)
        errors = []
        original = open

        def held(path, *args, **kwargs):
            if path == f'/proc/self/fd/{descriptor}/matrix_brightness':
                self.block(entered, release)
            return original(path, *args, **kwargs)

        def close():
            try:
                registration.drain()
                closed.set()
            except BaseException as error:
                errors.append(error)
        cleanup = None
        with patch('builtins.open', held):
            service.setBrightness(50, reply=Mock(), failure=Mock())
            try:
                self.assertTrue(entered.wait(2))
                registration.retire()
                cleanup = threading.Thread(target=close)
                cleanup.start()
                self.assertFalse(closed.wait(0.2))
                os.fstat(descriptor)  # The checked path must not become a reused FD.
                self.assertTrue(self.state.lock.acquire(timeout=1))
                self.state.lock.release()
            finally:
                release.set()
                if cleanup is not None:
                    cleanup.join(3)
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())
        callbacks.get(timeout=2)()
        self.assertEqual(self.fake.get('matrix_brightness'), '127')
        with self.assertRaises(OSError):
            os.fstat(descriptor)

    def test_constructor_resource_failure_retains_raw_pin_and_claim_for_explicit_retry(self):
        original = CandidateMouseDockPro._close_dock_directory
        descriptors, fail = [], [True]

        def close(service):
            if fail[0]:
                descriptors.append(service._dock_directory)
                raise OSError(errno.EBUSY, 'Held construction pin')
            original(service)
        self.fake.set('device_serial', '')
        registration = self.allocate()
        with patch.object(CandidateMouseDockPro, '_close_dock_directory', close):
            try:
                with self.assertRaises(OSError):
                    registration.execute(**self.kwargs)
                retained = self.state.quarantined[self.epoch]
                self.assertIsInstance(retained, CandidateMouseDockPro)
                os.fstat(descriptors[0])
                self.assertFalse(registration.drain())
                self.assertIs(self.state.quarantined[self.epoch], retained)
                os.fstat(descriptors[0])
            finally:
                fail[0] = False
            self.assertTrue(registration.drain())

    def test_failed_unpublication_retains_exact_claim_until_query_free_retry(self):
        registration = self.register()
        service = registration.service
        original = service._unpublish_dbus
        fail = [True]

        def unpublish():
            if fail[0]:
                raise OSError(errno.EIO, 'Held D-Bus object')
            original()
        # Replace the already-owned ledger callback, not a late attribute lookup.
        registration._resources.callbacks[1] = unpublish
        registration.retire()
        try:
            self.assertFalse(registration.drain())
            self.assertIs(self.state.claims['DOCK123'], self.epoch)
            self.assertIs(self.state.quarantined[self.epoch], registration)
        finally:
            fail[0] = False
        with patch('builtins.open', side_effect=AssertionError('Retry query')):
            self.assertTrue(registration.drain())

    def test_publication_failure_rolls_back_only_the_candidate(self):
        registration = self.allocate()
        with patch.object(DBusService, '_publish_dbus', side_effect=RuntimeError('Publication failed')):
            with self.assertRaisesRegex(RuntimeError, 'Publication failed'):
                registration.execute(**self.kwargs)
        self.assertEqual(self.collection.serials(), [])
        self.assertEqual(self.state.claims, {})

    def completion_drain(self, endpoint_error):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def completion(_value):
            self.assertFalse(self.state.lock._is_owned())
            self.block(entered, release)

        def fail(_service):
            raise ValueError('Endpoint error')

        def close():
            try:
                registration.drain()
                closed.set()
            except BaseException as error:
                errors.append(error)
        if endpoint_error:
            service._dispatch_dock(fail, (), {}, Mock(), completion, 's')
        else:
            service.getSerial(reply=completion, failure=Mock())
        dispatch = threading.Thread(target=callbacks.get(timeout=2))
        dispatch.start()
        cleanup = None
        try:
            self.assertTrue(entered.wait(2))
            registration.retire()
            cleanup = threading.Thread(target=close)
            cleanup.start()
            self.assertFalse(closed.wait(0.2))
            os.fstat(service._dock_directory)
        finally:
            release.set()
            dispatch.join(3)
            if cleanup is not None:
                cleanup.join(3)
        self.assertFalse(dispatch.is_alive())
        self.assertFalse(cleanup.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())

    def test_dispatching_success_callback_keeps_owner_and_pin_until_completion(self):
        self.completion_drain(False)

    def test_dispatching_error_callback_keeps_owner_and_pin_until_completion(self):
        self.completion_drain(True)

    def test_accepted_rpc_is_owned_before_operation_admission(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        original = service._dock_call
        errors = []

        def call():
            self.block(entered, release)
            return original()

        def close():
            try:
                registration.drain()
                closed.set()
            except BaseException as error:
                errors.append(error)
        cleanup = None
        with patch.object(service, '_dock_call', call):
            service.getSerial(reply=Mock(), failure=Mock())
            try:
                self.assertTrue(entered.wait(2))
                registration.retire()
                cleanup = threading.Thread(target=close)
                cleanup.start()
                self.assertFalse(closed.wait(0.2))
                os.fstat(service._dock_directory)
            finally:
                release.set()
                if cleanup is not None:
                    cleanup.join(3)
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())
        callbacks.get(timeout=2)()

    def test_constructor_failure_after_serial_reservation_retains_raw_owner_and_claim(self):
        original = CandidateMouseDockPro._close_dock_directory
        fail = [True]

        def close(service):
            if fail[0]:
                raise OSError(errno.EBUSY, 'Held construction pin')
            original(service)
        registration = self.allocate()
        with patch.object(CandidateMouseDockPro, '_close_dock_directory', close), patch.object(CandidateMouseDockPro, 'restore_brightness', side_effect=RuntimeError('Late constructor failure')):
            try:
                with self.assertRaisesRegex(RuntimeError, 'Late constructor failure'):
                    registration.execute(**self.kwargs)
                self.assertIs(self.state.claims['DOCK123'], self.epoch)
                self.assertIsInstance(self.state.quarantined[self.epoch], CandidateMouseDockPro)
                self.assertIsNone(registration.service)
            finally:
                fail[0] = False
            with patch('builtins.open', side_effect=AssertionError('Constructor retry query')):
                self.assertTrue(registration.drain())
        self.assertEqual(self.state.claims, {})

    def test_retirement_during_constructor_fences_remaining_work_and_releases_pin(self):
        registration = self.allocate()
        original = CandidateMouseDockPro._read_dock_serial
        descriptors = []

        def read(service):
            descriptors.append(service._dock_directory)
            value = original(service)
            registration.retire()
            return value
        with patch.object(CandidateMouseDockPro, '_read_dock_serial', read):
            with self.assertRaises(OSError):
                registration.execute(**self.kwargs)
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(self.state.claims, {})

    def test_drain_never_deletes_a_replaced_quarantine_record(self):
        registration = self.allocate()
        registration.retire()
        foreign = Mock()
        self.state.quarantine(self.epoch, foreign)
        self.assertFalse(registration.drain())
        self.assertIs(self.state.quarantined[self.epoch], foreign)
        foreign.close.assert_not_called()
        del self.state.quarantined[self.epoch]

    def test_retirement_does_not_delete_a_new_identity_even_for_the_same_service(self):
        registration = self.register()
        with self.state.lock:
            del self.collection[registration.identity.route.device_id]
            self.collection.add(self.epoch.device_id, 'DOCK123', registration.service)
            replacement = self.collection['DOCK123'].identity
        self.assertIsNot(replacement, registration.identity)
        registration.close()
        self.assertTrue(self.collection.is_current(replacement))

    def test_retirement_during_publication_rolls_back_the_uncommitted_owner(self):
        registration = self.allocate()

        def publish(_service):
            registration.retire()
        with patch.object(DBusService, '_publish_dbus', publish):
            with self.assertRaises(OSError):
                registration.execute(**self.kwargs)
        self.assertEqual(self.collection.serials(), [])
        self.assertEqual(self.state.claims, {})
        self.assertIsNone(registration.service._dock_directory)

    def test_failed_cleanup_preserves_foreign_quarantine(self):
        registration = self.register()
        registration.retire()
        fail = [True]

        def unpublish():
            if fail[0]:
                raise OSError(errno.EBUSY, 'Held publication')
        registration._resources.callbacks[1] = unpublish
        foreign = Mock()
        self.state.quarantine(self.epoch, foreign)
        try:
            self.assertFalse(registration.drain())
            self.assertIs(self.state.quarantined[self.epoch], foreign)
            self.assertIs(self.state.claims['DOCK123'], self.epoch)
            self.assertEqual(registration._resources.callbacks, [unpublish])
        finally:
            fail[0] = False
            if self.state.quarantined.get(self.epoch) is foreign:
                del self.state.quarantined[self.epoch]
        self.assertTrue(registration.drain())

    def test_failed_raw_constructor_retains_its_pin_without_overwriting_foreign_quarantine(self):
        registration = self.allocate()
        original = CandidateMouseDockPro._close_dock_directory
        fail, foreign = [True], Mock()

        def close(service):
            if fail[0]:
                raise OSError(errno.EBUSY, 'Held raw pin')
            original(service)

        def fail_construction(_service):
            self.state.quarantine(self.epoch, foreign)
            raise RuntimeError('Late constructor failure')
        with patch.object(CandidateMouseDockPro, '_close_dock_directory', close), patch.object(CandidateMouseDockPro, 'restore_brightness', fail_construction):
            try:
                with self.assertRaisesRegex(RuntimeError, 'Late constructor failure'):
                    registration.execute(**self.kwargs)
                self.assertIs(self.state.quarantined[self.epoch], foreign)
                self.assertIs(self.state.claims['DOCK123'], self.epoch)
                os.fstat(registration._raw._dock_directory)
            finally:
                fail[0] = False
            self.assertFalse(registration.drain())  # Its pin drains; foreign ownership remains.
            self.assertIsNone(registration._raw._dock_directory)
            self.assertIs(self.state.quarantined[self.epoch], foreign)
            del self.state.quarantined[self.epoch]
        self.assertTrue(registration.drain())
