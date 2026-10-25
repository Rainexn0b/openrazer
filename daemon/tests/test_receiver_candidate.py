# SPDX-License-Identifier: GPL-2.0-or-later

"""Real candidate profile/builders/monitor workers against temporary files only."""

# Real DBus methods are installed dynamically by the candidate constructor.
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
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless, RazerNagaV3ProWired
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, construct_device
from openrazer_daemon.misc.receiver_candidate import CandidateNagaReceiver, CandidateReceiverRegistration


class ReceiverCandidateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='receiver-candidate-')
        self.addCleanup(temporary.cleanup)
        self.fake = FakeDevice('razernagav3prowireless', serial='NAGA123\n', tmp_dir=temporary.name)
        self.addCleanup(self.fake.close)
        self.path = Path(self.fake._tmp_dir)
        self.fake.set('device_last_activity', '-1')
        self.config = configparser.ConfigParser()
        self.config['Startup'] = {'restore_persistence': 'false', 'battery_notifier': 'false'}
        self.persistence = configparser.ConfigParser()
        self.persistence.status = {'changed': False}
        self.state, self.collection = DeviceLifecycle(), DeviceCollection()
        self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        self.kwargs = {'device_path': str(self.path), 'device_number': 0, 'config': self.config,
                       'persistence': self.persistence, 'testing': True, 'additional_interfaces': [],
                       'additional_methods': [], 'unknown_serial_counter': {}}
        self.services, self.registrations = [], []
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

    def construct(self):
        service = construct_device(CandidateNagaReceiver, epoch=self.epoch,
                                   receiver_state=self.state, receiver_epoch=self.epoch,
                                   reserve_serial=lambda serial: self.state.reserve_serial(self.epoch, serial, self.collection),
                                   **self.kwargs)
        self.services.append(service)
        return service

    def register(self):
        with patch.object(DBusService, '_publish_dbus'):
            with self.state.gate(self.epoch.device_id):
                registration = CandidateReceiverRegistration(self.state, self.collection, self.epoch, **self.kwargs)
        self.registrations.append(registration)
        return registration

    def test_candidate_is_not_a_physical_registry_entry(self):
        self.assertNotIn(CandidateNagaReceiver, hardware.get_device_classes())
        self.assertEqual(len(hardware.get_device_classes()), 276)
        self.assertEqual(CandidateNagaReceiver.USB_PID, 0x00E8)
        self.assertEqual(CandidateNagaReceiver.DEVICE_ROLE, 'candidate')

    def test_construction_is_unpublished_with_no_mode_restore_or_workers(self):
        before = {name: (self.path / name).read_bytes() for name in self.fake.endpoints}
        service = self.construct()
        self.assertEqual(list(service.locations), [])
        self.assertEqual(service._receiver_stage, 'unbound')
        self.assertIsNone(service._mouse_monitor)
        self.assertIsNone(service._battery_manager)
        self.assertEqual(self.state.workers, set())
        self.assertEqual({name: (self.path / name).read_bytes() for name in self.fake.endpoints}, before)
        with self.assertRaises(OSError):
            service.getSerial()
        with self.assertRaises(OSError):
            service.get_driver_path('dpi')
        self.assertEqual(service._receiver_serial, 'NAGA123')

    def test_registration_uses_real_mode_verification_and_fenced_endpoints(self):
        registration = self.register()
        service, owner = registration.service, registration.owner
        self.assertIs(owner.service, service)
        self.assertIs(service.receiver_operations, owner.operations)
        self.assertEqual(service.getSerial(), 'NAGA123')
        self.assertEqual(service.getVidPid(), [0x1532, 0x00E8])
        self.assertEqual(service.getDeviceMode(), '3:0')
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x03\0')
        self.assertEqual(service.getDPI(), [800, 800])
        service.setDPI(1600, 3200)
        self.assertEqual(self.fake.get('dpi'), '1600:3200')
        self.assertEqual(self.fake.get('poll_rate'), '500')
        self.assertIs(self.collection['NAGA123'].identity, owner.identity)
        self.assertIs(self.state.claims['NAGA123'], self.epoch)
        self.assertIsNone(service._construction_guard)
        self.assertEqual(list(inspect.signature(service.setDPI).parameters), ['dpi_x', 'dpi_y'])

    def test_all_dynamic_methods_are_candidate_wrappers_and_keep_signatures(self):
        service = self.construct()
        key = next(key for key in service._dbus_class_table if key.endswith('.CandidateNagaReceiver'))
        methods = [method for interface, members in service._dbus_class_table[key].items()
                   if interface.startswith('razer.') for method in members.values()]
        self.assertGreater(len(methods), 60)
        for method in methods:
            self.assertTrue(hasattr(method, '__wrapped__'), method.__name__)
            self.assertEqual(inspect.signature(method), inspect.signature(method.__wrapped__))
        for name in ('getDPI', 'setDPI', 'getPollRate', 'setPollRate', 'getDeviceMode', 'setDeviceMode', 'getDeviceName', 'getBattery'):
            method = getattr(service, name)
            with self.subTest(name=name), self.assertRaises(OSError):
                arguments = [0] * len(inspect.signature(method).parameters)
                method(*arguments)

    def test_pin_lifetime_and_close_are_query_free(self):
        registration = self.register()
        service = registration.service
        descriptor = service._receiver_directory
        registration.retire()
        with patch('builtins.open', side_effect=AssertionError('Query during cleanup')), \
                patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close called')):
            self.assertTrue(registration.drain())
            service.close()
        with self.assertRaises(OSError) as raised:
            os.fstat(descriptor)
        self.assertEqual(raised.exception.errno, errno.EBADF)
        self.assertEqual(self.state.claims, {})
        self.assertNotIn('NAGA123', self.collection)

    def test_retirement_rejects_late_python_and_dbus_io_without_waiting_for_mode_lock(self):
        registration = self.register()
        service = registration.service
        entered, release, retired = threading.Event(), threading.Event(), threading.Event()

        def mode_holder():
            with service._device_mode_lock:
                entered.set()
                release.wait(3)
        holder = threading.Thread(target=mode_holder)
        holder.start()
        worker = threading.Thread(target=lambda: (registration.retire(), retired.set()))
        try:
            self.assertTrue(entered.wait(2))
            worker.start()
            self.assertTrue(retired.wait(1), 'Retirement waited for a mode mutex under collection lock')
            for callback, args in ((service.get_driver_path, ('dpi',)), (service.get_device_mode, ()), (service.set_device_mode, (3, 0))):
                with self.assertRaises(OSError):
                    callback(*args)
            with self.assertRaises(OSError) as raised:
                service.setPollRate(1000)
            self.assertEqual(raised.exception.errno, errno.ECANCELED)
            service.notify(('effect', object(), 'setSpectrum'))  # Late collection snapshot is ignored.
        finally:
            release.set()
            holder.join(3)
            worker.join(3)
        self.assertFalse(holder.is_alive())
        self.assertFalse(worker.is_alive())
        self.assertTrue(registration.drain())

    def test_cached_endpoint_still_counts_as_an_operation(self):
        registration = self.register()
        service = registration.service
        before = service.getDriverVersion()
        with patch.object(service.receiver_operations, 'operation', wraps=service.receiver_operations.operation) as admitted:
            self.assertEqual(service.getDriverVersion(), before)
        admitted.assert_called_once()

    def test_serial_is_strict_and_never_generated_for_enrollment(self):
        for serial in ('', 'UNKNOWN_BAD\n', 'lowercase\n', 'A' * 23 + '\n', 'NAGA123', 'NAGA123\n\n'):
            with self.subTest(serial=serial):
                self.fake.set('device_serial', serial)
                with self.assertRaises(OSError):
                    self.construct()
                self.assertEqual(self.state.claims, {})
                self.assertEqual(self.state.workers, set())
        self.fake.set('device_serial', 'NAGA123\n')

    def test_constructor_cancellation_releases_pin_before_background_start(self):
        original = CandidateNagaReceiver._read_receiver_serial
        descriptors = []

        def read(service):
            descriptors.append(service._receiver_directory)
            value = original(service)
            self.epoch.cancelled.set()
            return value
        with patch.object(CandidateNagaReceiver, '_read_receiver_serial', read):
            with self.assertRaises(OSError):
                self.construct()
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        self.assertEqual(self.state.workers, set())

    def test_source_record_replacement_is_never_removed_by_stale_cleanup(self):
        registration = self.register()
        old = registration.owner.identity
        del self.collection[old.route.device_id]
        self.collection.add(old.route.device_id, 'OTHER', Mock())
        new = self.collection['OTHER'].identity
        registration.retire()
        self.assertTrue(registration.drain())
        self.assertTrue(self.collection.is_current(new))
        self.assertNotEqual(new, old)

    def test_mode_write_that_does_not_verify_rolls_back_without_legacy_close(self):
        with patch.object(CandidateNagaReceiver, 'get_device_mode', lambda self: '0:0'), \
                patch.object(RazerDevice, 'close', side_effect=AssertionError('Legacy close')):
            with self.assertRaises(OSError) as raised:
                self.register()
        self.assertEqual(raised.exception.errno, errno.EAGAIN)
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.claims, {})
        self.assertNotIn('NAGA123', self.collection)

    def test_activation_and_publication_failures_do_not_leak_workers_or_claims(self):
        with patch.object(DBusService, '_publish_dbus', side_effect=RuntimeError('Publication failed')):
            with self.assertRaisesRegex(RuntimeError, 'Publication failed'):
                CandidateReceiverRegistration(self.state, self.collection, self.epoch, **self.kwargs)
        self.assertEqual(self.state.workers, set())
        self.assertEqual(self.state.claims, {})
        self.assertEqual(self.collection.serials(), [])

    def test_real_monitors_are_started_only_after_enrollment_and_fenced_for_lifetime(self):
        registration = self.register()
        service = registration.service
        # Joining after retirement proves the actual worker implementations, not
        # fake starts, released their admitted work and shared worker ownership.
        workers = [service._mouse_monitor, service._battery_manager._battery_thread]
        self.assertTrue(all(worker.ident is not None for worker in workers))
        registration.retire()
        self.assertTrue(registration.drain())
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(service.receiver_operations._active, 0)
        self.assertEqual(self.state.workers, set())

    def dispatcher(self, service):
        callbacks = queue.Queue()
        service._receiver_idle_add = callbacks.put
        return callbacks

    def drain_rpc_workers(self):
        with self.state.lock:
            workers = [worker for worker in self.state.workers if worker.name == 'razer-receiver-rpc']
        for worker in workers:
            worker.join(3)
            self.assertFalse(worker.is_alive(), 'RPC worker did not drain')

    def test_async_reply_shapes_match_the_existing_dbus_signatures(self):
        service = self.register().service
        callbacks = self.dispatcher(service)
        for name in ('getSerial', 'getFirmware', 'getDPI', 'getDPIStages', 'getPollRate'):
            method = getattr(service, name)
            expected = method()
            reply, failure = Mock(), Mock()
            method(reply=reply, failure=failure)
            emit = callbacks.get(timeout=2)
            self.assertEqual(method._dbus_async_callbacks, ('reply', 'failure'))
            emit()
            self.drain_rpc_workers()
            if len(tuple(dbus.Signature(method._dbus_out_signature))) == 1:
                reply.assert_called_once_with(expected)
            else:
                reply.assert_called_once_with(*expected)
            failure.assert_not_called()
        reply, failure = Mock(), Mock()
        service.setDPI(1600, 3200, reply=reply, failure=failure)
        callbacks.get(timeout=2)()
        self.drain_rpc_workers()
        reply.assert_called_once_with()
        failure.assert_not_called()

    def test_pending_reply_is_cancelled_without_waiting_for_a_stopped_dispatcher(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        reply, failure = Mock(), Mock()
        service.getSerial(reply=reply, failure=failure)
        emit = callbacks.get(timeout=2)
        registration.retire()
        self.assertTrue(registration.drain())
        self.drain_rpc_workers()
        self.assertEqual(service._receiver_jobs, 0)
        self.assertEqual(service._receiver_replies, {})
        emit()
        reply.assert_not_called()
        self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.NotReady')

    def test_admitted_completion_drains_before_unpublication_without_collection_lock(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def reply(_value):
            self.assertFalse(self.state.lock._is_owned())
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing reply release')

        def drain():
            try:
                registration.drain()
                closed.set()
            except BaseException as error:
                errors.append(error)
        service.getSerial(reply=reply, failure=Mock())
        emit = callbacks.get(timeout=2)
        dispatch = threading.Thread(target=emit)
        dispatch.start()
        cleanup = None
        try:
            self.assertTrue(entered.wait(2))
            registration.retire()
            cleanup = threading.Thread(target=drain)
            cleanup.start()
            self.assertFalse(closed.is_set(), 'Drain escaped an admitted reply callback')
            self.assertTrue(self.state.lock.acquire(timeout=1))
            self.state.lock.release()
        finally:
            release.set()
            dispatch.join(3)
            if cleanup is not None:
                cleanup.join(3)
        self.assertFalse(dispatch.is_alive())
        self.assertFalse(cleanup.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(closed.is_set())

    def test_rpc_queue_bounds_include_undelivered_callbacks(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        replies, failures, queued = [], [], []
        for _ in range(16):
            reply, failure = Mock(), Mock()
            service.getSerial(reply=reply, failure=failure)
            queued.append(callbacks.get(timeout=2))
            replies.append(reply)
            failures.append(failure)
        with self.assertRaises(dbus.DBusException) as raised:
            service.getSerial(reply=Mock(), failure=Mock())
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.Busy')
        self.assertEqual(service._receiver_jobs, 16)
        registration.retire()
        self.assertTrue(registration.drain())
        self.drain_rpc_workers()
        for emit in queued:
            emit()
        self.assertTrue(all(not reply.called for reply in replies))
        self.assertTrue(all(failure.called for failure in failures))
        self.assertEqual(service._receiver_jobs, 0)

    def test_rpc_thread_construction_and_start_failures_balance_ownership(self):
        service = self.register().service
        for name in ('Thread', 'Thread.start'):
            with patch('openrazer_daemon.misc.receiver_candidate.threading.' + name, side_effect=RuntimeError('No RPC worker')):
                with self.assertRaisesRegex(RuntimeError, 'No RPC worker'):
                    service.getSerial(reply=Mock(), failure=Mock())
            self.assertEqual(service._receiver_jobs, 0)
            self.assertEqual(service._receiver_replies, {})
            self.assertFalse(any(worker.name == 'razer-receiver-rpc' for worker in self.state.workers))

    def test_error_reply_stays_owned_until_an_admitted_callback_completes(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def fail(_service):
            raise ValueError('Endpoint failure')

        def failure(error):
            self.assertIsInstance(error, ValueError)
            self.assertFalse(self.state.lock._is_owned())
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing failure reply release')

        def close():
            try:
                registration.drain()
                drained.set()
            except BaseException as error:
                errors.append(error)
        service._dispatch_receiver(fail, (), {}, Mock(), failure, 's')
        dispatch = threading.Thread(target=callbacks.get(timeout=2))
        dispatch.start()
        cleanup = None
        try:
            self.assertTrue(entered.wait(2))
            registration.retire()
            cleanup = threading.Thread(target=close)
            cleanup.start()
            self.assertFalse(drained.wait(0.3), 'Drain escaped an admitted error reply')
        finally:
            release.set()
            dispatch.join(3)
            if cleanup is not None:
                cleanup.join(3)
        self.assertEqual(errors, [])
        self.assertFalse(dispatch.is_alive())
        self.assertFalse(cleanup.is_alive())
        self.assertTrue(drained.is_set())

    def test_accepted_rpc_is_drained_even_before_worker_operation_admission(self):
        registration = self.register()
        service = registration.service
        callbacks = self.dispatcher(service)
        original = service._receiver_call
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        errors = []
        reply, failure = Mock(), Mock()

        def call():
            if threading.current_thread().name == 'razer-receiver-rpc':
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing RPC admission release')
            return original()

        def close():
            try:
                registration.drain()
                drained.set()
            except BaseException as error:
                errors.append(error)
        cleanup = None
        with patch.object(service, '_receiver_call', call):
            service.getSerial(reply=reply, failure=failure)
            try:
                self.assertTrue(entered.wait(2))
                registration.retire()
                cleanup = threading.Thread(target=close)
                cleanup.start()
                self.assertFalse(drained.wait(0.3), 'Drain escaped an accepted RPC worker')
            finally:
                release.set()
                if cleanup is not None:
                    cleanup.join(3)
                self.drain_rpc_workers()
        self.assertEqual(errors, [])
        self.assertFalse(cleanup.is_alive())
        self.assertTrue(drained.is_set())
        self.assertEqual(service._receiver_jobs, 0)
        callbacks.get(timeout=2)()
        reply.assert_not_called()
        self.assertEqual(failure.call_args.args[0].get_dbus_name(), 'org.razer.Error.NotReady')

    def test_candidate_runtime_methods_do_not_modify_ordinary_physical_classes(self):
        profiles = hardware.get_device_classes()
        before = {profile: (dict(vars(profile)), {interface: dict(methods) for interface, methods in
                                                  profile._dbus_class_table[profile.__module__ + '.' + profile.__name__].items()}) for profile in profiles}
        self.register()
        for profile, (attributes, methods) in before.items():
            with self.subTest(profile=profile.__name__):
                self.assertEqual(dict(vars(profile)), attributes)
                self.assertEqual(profile._dbus_class_table[profile.__module__ + '.' + profile.__name__], methods)
        for profile in (RazerNagaV3ProWired, RazerNagaV3ProWireless):
            self.assertFalse(hasattr(profile, '_dispatch_receiver'))

    def test_actual_monitor_and_battery_start_failures_roll_back_owned_resources(self):
        for worker_name in ('_MouseMonitor', '_BatteryNotifier'):
            epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
            with patch('openrazer_daemon.misc.receiver_candidate.' + worker_name + '.start', side_effect=RuntimeError('Worker start failed')):
                with self.assertRaisesRegex(RuntimeError, 'Worker start failed'):
                    with self.state.gate(epoch.device_id):
                        CandidateReceiverRegistration(self.state, self.collection, epoch, **self.kwargs)
            self.assertEqual(self.state.workers, set())
            self.assertEqual(self.state.claims, {})
            self.assertEqual(self.collection.serials(), [])

    def test_active_battery_query_is_fenced_and_exits_without_thread_exceptions(self):
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        original = CandidateNagaReceiver.get_driver_path
        self.config['Startup']['battery_notifier'] = 'true'
        self.config['Startup']['battery_notifier_freq'] = '1'
        thread_errors = []

        def path(service, name):
            if name == 'charge_level':
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing battery release')
            return original(service, name)

        def stop(registration):
            registration.drain()
            drained.set()
        closer = None
        with patch.object(CandidateNagaReceiver, 'get_driver_path', path), patch('threading.excepthook', thread_errors.append):
            registration = self.register()
            try:
                self.assertTrue(entered.wait(2))
                registration.retire()
                closer = threading.Thread(target=stop, args=(registration,))
                closer.start()
                self.assertFalse(drained.is_set())
            finally:
                release.set()
                if closer is not None:
                    closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertTrue(drained.is_set())
        self.assertEqual(thread_errors, [])

    def test_monitor_mode_io_drains_after_nonblocking_retirement(self):
        entered, release, drained = threading.Event(), threading.Event(), threading.Event()
        original = CandidateNagaReceiver.get_driver_path
        self.fake.set('device_last_activity', '0')
        errors = []

        def path(service, name):
            if name == 'device_mode' and threading.current_thread() is service._mouse_monitor:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError('Missing monitor release')
            return original(service, name)

        def drain(registration):
            try:
                registration.drain()
                drained.set()
            except BaseException as error:
                errors.append(error)
        closer = None
        with patch.object(CandidateNagaReceiver, 'get_driver_path', path):
            registration = self.register()
            try:
                self.assertTrue(entered.wait(2))
                registration.retire()
                closer = threading.Thread(target=drain, args=(registration,))
                closer.start()
                self.assertFalse(drained.is_set())
            finally:
                release.set()
                if closer is not None:
                    closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(drained.is_set())
        self.assertEqual(self.fake.get('device_mode', binary=True), b'\x03\0')

    def test_pinned_source_does_not_follow_reused_pathname(self):
        service = self.register().service
        retired = self.path.with_name('retired-receiver')
        self.path.rename(retired)
        replacement = None
        try:
            replacement = FakeDevice('razernagav3prowireless', serial='OTHER\n', tmp_dir=str(self.path.parent))
            replacement.set('dpi', '999:999')
            self.assertEqual(service.getDPI(), [800, 800])
            self.assertEqual(service.getSerial(), 'NAGA123')
        finally:
            if replacement is not None:
                replacement.close()
            retired.rename(self.path)
