# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit candidate receiver using real compat endpoints; never auto-selected.

This is not a physical-registry entry or a retrofit of a running legacy device.
Construction defers mode, workers and restores until exact owner enrollment.
Registration/removal are worker-only APIs below; event/CLI activation is unwired.
"""

from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
from functools import wraps
import inspect
import logging
import os
from pathlib import Path
import re
import threading

import dbus
import dbus.service

from openrazer_daemon.hardware.device_base import DeviceNotReadyError
from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless, _NagaV3ProProfile
from openrazer_daemon.misc.battery_notifier import BatteryManager, BatteryNotifier
from openrazer_daemon.misc.device_lifecycle import ConstructionResources, DiscoveryCancelled, construct_device, own_cleanup, release_device
from openrazer_daemon.misc.mouse_monitor import MouseMonitor
from openrazer_daemon.misc.receiver_handover import CooperativeReceiver, ReceiverOperations


@dataclass(eq=False)
class _Reply:
    delivered: threading.Event = field(default_factory=threading.Event)
    dispatching: bool = False
    cancelled: bool = False


def _fenced(function):
    @wraps(function)
    def call(self, *args, **kwargs):
        with self._receiver_call():
            return function(self, *args, **kwargs)
    return call


class _ReceiverOperations(ReceiverOperations):
    def __init__(self, state, stop, jobs_drained):
        super().__init__(state)
        self._stop = stop
        self._jobs_drained = jobs_drained

    def retire(self):
        with self.state.lock:
            super().retire()
            self._stop()  # Raw stop signals only: no mode mutex, I/O or joins.

    def drain(self):
        super().drain()
        # Dispatch admission precedes the worker entering operation(), and an
        # error completion may run after that operation exits. Own both windows
        # until the accepted job has finished, before unpublication or pin close.
        self._jobs_drained.wait()


def _background(worker, parent, run):
    # The complete worker lifetime, including cached activity reads and notify
    # subprocesses, is admitted. Stop requests are signalled before any drain.
    try:
        with parent._receiver_call():
            run()
    except OSError as error:
        if not parent._receiver_stopped.is_set():
            parent.logger.warning('Candidate receiver worker stopped: %s', error)
    finally:
        with parent._receiver_state.lock:
            parent._receiver_state.workers.discard(worker)


class _MouseMonitor(MouseMonitor):
    def run(self):
        _background(self, self._parent, super().run)


class _BatteryNotifier(BatteryNotifier):
    def __init__(self, parent, *args):
        self._receiver_parent = parent
        super().__init__(parent, *args)

    def run(self):
        _background(self, self._receiver_parent, super().run)


class _BatteryManager(BatteryManager):
    def __init__(self, parent, device_number, device_name):
        self._logger = logging.getLogger(f'razer.device{device_number}.batterymanager')
        self._parent, self._is_closed = parent, True
        self._battery_thread = _BatteryNotifier(parent, device_number, device_name)
        self._is_closed = False
        own_cleanup(parent, self.close)
        with parent._receiver_state.lock:
            parent._receiver_checkpoint()
            parent._battery_manager = self  # Retirement must see it before start.
            parent._start_receiver_worker(self._battery_thread)


class CandidateNagaReceiver(RazerNagaV3ProWireless):
    """Non-registry candidate. Normal Naga wired/receiver classes are unchanged."""
    DEVICE_ROLE = 'candidate'
    _dbus_class_table: dict
    _construction_resources: ConstructionResources

    def __init__(self, *args, receiver_state, receiver_epoch, **kwargs):
        if not isinstance(getattr(self, '_construction_resources', None), ConstructionResources) or not getattr(self, '_defer_dbus_registration', False):
            raise ValueError('Candidate receiver must use owned deferred construction')
        self._receiver_state, self._receiver_epoch = receiver_state, receiver_epoch
        self._receiver_stage = 'constructing'
        self._receiver_thread = threading.current_thread()
        self._receiver_stopped = threading.Event()
        self._receiver_replies = {}
        self._receiver_jobs = 0
        self._receiver_jobs_drained = threading.Event()
        self._receiver_jobs_drained.set()
        from gi.repository import GLib
        self._receiver_idle_add = GLib.idle_add
        self._receiver_operations = _ReceiverOperations(receiver_state, self._request_receiver_stop, self._receiver_jobs_drained)
        self._device_mode_lock = threading.RLock()
        self._mouse_monitor = self._battery_manager = None
        self._receiver_directory = None
        path = Path(kwargs['device_path'])
        if (path.name != receiver_epoch.device_id or str(path) != receiver_epoch.sys_path
                or not re.fullmatch(r'0003:1532:00E8\.[0-9A-F]{4}', path.name, re.ASCII)):
            raise ValueError('Candidate receiver needs an exact original-receiver control path')
        self._receiver_checkpoint()
        self._receiver_directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        own_cleanup(self, self._close_receiver_directory)
        own_cleanup(self, self._request_receiver_stop)
        self._receiver_serial = self._read_receiver_serial()
        kwargs['device_path'] = f'/proc/self/fd/{self._receiver_directory}'
        # Reuse the real profile/base initialization and endpoint implementations,
        # bypassing only the legacy wireless constructor's eager monitor start.
        _NagaV3ProProfile.__init__(self, *args, **kwargs)
        self._receiver_checkpoint()
        self._receiver_stage = 'unbound'

    @property
    def receiver_operations(self):
        return self._receiver_operations

    def _receiver_checkpoint(self):
        if self._receiver_stage == 'constructing' and threading.current_thread() is self._receiver_thread:
            self._receiver_epoch.check()
            if self._receiver_stopped.is_set():
                raise DiscoveryCancelled()
        else:
            self._receiver_operations.checkpoint()

    @contextmanager
    def _receiver_call(self):
        if self._receiver_stage == 'constructing' and threading.current_thread() is self._receiver_thread:
            self._receiver_checkpoint()
            yield
            self._receiver_checkpoint()
            return
        if self._receiver_stage not in ('activating', 'active') or (
                self._receiver_stage == 'activating' and threading.current_thread() is not self._receiver_thread):
            raise DiscoveryCancelled()
        with self._receiver_operations.operation():
            yield
            self._receiver_operations.checkpoint()

    def _read_receiver_serial(self, *, checkpoint=None):
        check = self._receiver_checkpoint if checkpoint is None else checkpoint
        check()
        descriptor = os.open('device_serial', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=self._receiver_directory)
        try:
            with os.fdopen(descriptor, 'rb') as stream:
                descriptor = None
                value = stream.read(24)
        finally:
            if descriptor is not None:
                os.close(descriptor)
        check()
        if not re.fullmatch(rb'[A-Z0-9]{1,22}\n', value, re.ASCII):
            raise DeviceNotReadyError(errno.EAGAIN, 'Candidate receiver serial is not ready')
        return value[:-1].decode('ascii')

    def verify_unpublished_receiver(self, serial):
        """Worker-only pinned identity read, not permission for settings or mode."""
        def check():
            with self._receiver_state.lock:
                if (self._receiver_stage != 'unbound' or self._receiver_stopped.is_set()
                        or threading.current_thread() is not self._receiver_thread
                        or not self._receiver_state.current(self._receiver_epoch)):
                    raise DiscoveryCancelled()
        if self._read_receiver_serial(checkpoint=check) != serial or self._receiver_serial != serial:
            raise DeviceNotReadyError(errno.ESTALE, 'Prepared receiver identity changed')

    def _close_receiver_directory(self):
        directory, self._receiver_directory = self._receiver_directory, None
        if directory is not None:
            os.close(directory)

    def _request_receiver_stop(self):
        self._receiver_stopped.set()
        self._receiver_stage = 'retired'
        monitor = self._mouse_monitor
        if monitor is not None:
            monitor._shutdown.set()  # Unlike legacy setter, never wait on mode I/O.
        manager = self._battery_manager
        if manager is not None:
            manager._battery_thread._shutdown = True
        with self._receiver_state.lock:
            for completion in self._receiver_replies.values():
                completion.cancelled = True
                if not completion.dispatching:
                    completion.delivered.set()  # Never wait for a queued GLib callback.

    def _start_receiver_worker(self, worker):
        with self._receiver_state.lock:
            self._receiver_checkpoint()
            self._receiver_state.workers.add(worker)
            try:
                worker.start()
            except BaseException:
                self._receiver_state.workers.discard(worker)
                raise

    def activate_receiver(self):
        """Owner bound, worker thread only; no publication until this succeeds."""
        if self._receiver_stage != 'unbound':
            raise DiscoveryCancelled()
        self._receiver_thread = threading.current_thread()
        self._receiver_stage = 'activating'
        with self._receiver_call():
            if self._read_receiver_serial() != self._receiver_serial:
                raise DeviceNotReadyError(errno.ESTALE, 'Receiver serial changed during registration')
            if self.DRIVER_MODE:
                self.set_device_mode(3, 0)
                if self.get_device_mode() != '3:0':
                    raise DeviceNotReadyError(errno.EAGAIN, 'Candidate receiver driver mode did not verify')
            if self._read_receiver_serial() != self._receiver_serial:
                raise DeviceNotReadyError(errno.ESTALE, 'Receiver serial changed during mode verification')
            self._receiver_checkpoint()
            self._receiver_stage = 'active'
            self._mouse_monitor = _MouseMonitor(self._device_number, self)
            own_cleanup(self, self._stop_mouse_monitor)
            self._start_receiver_worker(self._mouse_monitor)
            self._init_battery_manager()

    def _init_battery_manager(self):
        if self._receiver_stage == 'constructing':
            return  # Deliberately deferred, not inherited eager startup.
        with self._receiver_call():
            self._battery_manager = _BatteryManager(self, self._device_number, getattr(self, 'getDeviceName')())
            self._battery_manager.active = self.config.getboolean('Startup', 'battery_notifier', fallback=False)
            self._battery_manager.frequency = self.config.getint('Startup', 'battery_notifier_freq', fallback=600)
            self._battery_manager.percent = self.config.getint('Startup', 'battery_notifier_percent', fallback=33)

    def get_driver_path(self, driver_filename):
        self._receiver_checkpoint()
        if not isinstance(driver_filename, str) or '/' in driver_filename or driver_filename in ('', '.', '..'):
            raise ValueError('Receiver attribute must be a single filename')
        return super().get_driver_path(driver_filename)

    @_fenced
    def get_serial(self):
        return self._receiver_serial  # Strictly verified; never generate an authorization serial.

    def set_device_mode(self, mode_id, param):
        if self._receiver_stage == 'constructing':
            self._receiver_checkpoint()
            return  # Base initializes intent; actual mode I/O is deferred.
        with self._receiver_call():
            return super().set_device_mode(mode_id, param)

    def restore_dpi_poll_rate(self):
        if self._receiver_stage != 'constructing':
            with self._receiver_call():
                return super().restore_dpi_poll_rate()

    def restore_brightness(self):
        if self._receiver_stage != 'constructing':
            with self._receiver_call():
                return super().restore_brightness()

    def restore_effect(self):
        if self._receiver_stage != 'constructing':
            with self._receiver_call():
                return super().restore_effect()

    get_device_mode = _fenced(RazerNagaV3ProWireless.get_device_mode)
    suspend_device = _fenced(RazerNagaV3ProWireless.suspend_device)
    resume_device = _fenced(RazerNagaV3ProWireless.resume_device)
    disable_brightness = _fenced(RazerNagaV3ProWireless.disable_brightness)
    set_persistence = _fenced(RazerNagaV3ProWireless.set_persistence)
    _set_custom_effect = _fenced(RazerNagaV3ProWireless._set_custom_effect)
    _set_key_row = _fenced(RazerNagaV3ProWireless._set_key_row)

    def notify(self, message):
        try:
            with self._receiver_call():
                return super().notify(message)
        except OSError as error:
            if error.errno not in (errno.ECANCELED, errno.ESTALE):
                raise
            # A collection notification snapshot can include a retired sibling;
            # ignore it without changing another device's effect operation.

    def add_dbus_method(self, interface_name, function_name, function, in_signature=None, out_signature=None, byte_arrays=False):
        callback = getattr(function, '__func__', function)

        @wraps(callback)
        def call(self, *args, reply=None, failure=None, **kwargs):
            if reply is not None or failure is not None:
                if not callable(reply) or not callable(failure):
                    raise ValueError('Both D-Bus completion callbacks are required')
                self._dispatch_receiver(callback, args, kwargs, reply, failure, out_signature)
                return None
            # Internal callers (battery/effect helpers) need the normal OSError
            # cancellation contract. D-Bus errors are mapped by async completion.
            with self._receiver_call():
                return callback(self, *args, **kwargs)
        # Base copy_func copies code only, dropping signature metadata. Install
        # candidate async dispatch directly, retaining external D-Bus signatures
        # and the legacy Python signature used by restore/effect helpers.
        call.__name__ = function_name
        signature = inspect.signature(callback)
        call.__signature__ = signature.replace(parameters=[*signature.parameters.values(),
                                                           inspect.Parameter('reply', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None),
                                                           inspect.Parameter('failure', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None)])
        method = dbus.service.method(interface_name, in_signature=in_signature, out_signature=out_signature,
                                     byte_arrays=byte_arrays, async_callbacks=('reply', 'failure'))(call)
        method.__signature__ = signature
        key = next(key for key in self._dbus_class_table if key.endswith('.' + self.__class__.__name__))
        self._dbus_class_table[key].setdefault(interface_name, {})[function_name] = method
        setattr(self.__class__, function_name, method)

    def _dispatch_receiver(self, callback, args, kwargs, reply, failure, out_signature):
        token, completion = object(), _Reply()
        delivered = completion.delivered

        def schedule(value, error):
            def emit():
                try:
                    with self._receiver_state.lock:
                        completion.dispatching = True
                        current = (not completion.cancelled and self._receiver_stage == 'active' and not self._receiver_stopped.is_set()
                                   and self._receiver_operations._current is not None and self._receiver_operations._current())
                    if not current:
                        failure(dbus.DBusException('Receiver registration retired', name='org.razer.Error.NotReady'))
                    elif error is not None:
                        failure(error)
                    elif not out_signature:
                        reply()
                    elif len(tuple(dbus.Signature(out_signature))) == 1:
                        reply(value)
                    else:
                        reply(*value)
                finally:
                    with self._receiver_state.lock:
                        completion.dispatching = False
                        delivered.set()
                return False
            self._receiver_idle_add(emit)

        def run():
            scheduled = False
            try:
                with self._receiver_call():
                    value = callback(self, *args, **kwargs)
                    schedule(value, None)
                    scheduled = True
                    delivered.wait()
            except BaseException as error:
                if not scheduled:
                    try:
                        schedule(None, error)
                        delivered.wait()
                    except Exception as dispatch_error:
                        self.logger.warning('Could not complete receiver D-Bus call: %s', dispatch_error)
            finally:
                with self._receiver_state.lock:
                    self._receiver_replies.pop(token, None)
                    self._receiver_jobs -= 1
                    self._receiver_state.workers.discard(threading.current_thread())
                    if not self._receiver_jobs:
                        self._receiver_jobs_drained.set()

        with self._receiver_state.lock:
            if self._receiver_stage != 'active' or self._receiver_stopped.is_set():
                raise dbus.DBusException('Receiver is not ready', name='org.razer.Error.NotReady')
            if self._receiver_jobs >= 16:
                raise dbus.DBusException('Receiver request queue is full', name='org.razer.Error.Busy')
            self._receiver_jobs += 1
            self._receiver_jobs_drained.clear()
            self._receiver_replies[token] = completion
            worker = None
            try:
                worker = threading.Thread(target=run, name='razer-receiver-rpc', daemon=True)
                self._receiver_state.workers.add(worker)
                worker.start()
            except BaseException:
                self._receiver_replies.pop(token, None)
                self._receiver_jobs -= 1
                if worker is not None:
                    self._receiver_state.workers.discard(worker)
                if not self._receiver_jobs:
                    self._receiver_jobs_drained.set()
                raise

    def close(self):
        """Candidate cleanup is query-free even on ordinary explicit removal."""
        operations = getattr(self, '_receiver_operations', None)
        if operations is not None:
            operations.retire()
            operations.drain()
        resources = getattr(self, '_construction_resources', None)
        if isinstance(resources, ConstructionResources):
            if not resources.close(getattr(self, 'logger', logging.getLogger('razer.receiver'))):
                raise OSError(errno.EBUSY, 'Candidate receiver cleanup remains owned')
        self._is_closed = True


class CandidateReceiverRegistration:
    """Worker-only registration transaction, used by future event adapters.

    Caller must own state.gate(epoch.device_id) across construct/enroll/activate/
    publication and own/drain that worker. No global/default device selector calls
    this API. retire is I/O-free; drain/removal must run outside collection locks.
    """

    def __init__(self, state, collection, epoch, **kwargs):
        self._initialize(state, collection, epoch)
        self.execute(**kwargs)

    def _initialize(self, state, collection, epoch):
        self.state, self.collection, self.epoch = state, collection, epoch
        self.service = self.owner = None
        self._resources = ConstructionResources()
        self._started = False

    @classmethod
    def deferred(cls, state, collection, epoch):
        """Allocate an I/O-free owner before an asynchronous worker can start."""
        registration = cls.__new__(cls)
        registration._initialize(state, collection, epoch)
        return registration

    def execute(self, **kwargs):
        with self.state.lock:
            if self._started or not self.state.current(self.epoch):
                raise DiscoveryCancelled()
            self._started = True
        self._register(**kwargs)

    def prepare_return(self, serial, **kwargs):
        """Construct inertly while another exact owner retains the serial claim.

        The caller owns rollback/drain on every failure. No enrollment, mode,
        workers or publication occurs; a serial string alone cannot publish.
        """
        with self.state.lock:
            if self._started or not self.state.current(self.epoch):
                raise DiscoveryCancelled()
            self._started = True

        def expected(value):
            if value != serial:
                raise OSError(errno.ESTALE, 'Receiver serial does not match dock source')
        self._construct(expected, **kwargs)
        self.verify_prepared(serial)

    def verify_prepared(self, serial):
        if self.service is None or self.owner is not None or not self._started:
            raise DiscoveryCancelled()
        self.service.verify_unpublished_receiver(serial)

    def publish_prepared(self):
        """Only after atomic claim transfer; caller still owns failure rollback."""
        with self.state.lock:
            if (self.service is None or self.owner is not None or not self._started
                    or self.epoch.serial != self.service.serial
                    or self.state.claims.get(self.service.serial) is not self.epoch):
                raise OSError(errno.ESTALE, 'Prepared receiver has no transferred serial claim')
        self._publish()

    def _register(self, **kwargs):
        try:
            self._construct(lambda serial: self.state.reserve_serial(self.epoch, serial, self.collection), **kwargs)
            self._publish()
        except BaseException:
            self.retire()
            self.drain()
            raise

    def _construct(self, reserve_serial, **kwargs):
        self.service = construct_device(
            CandidateNagaReceiver, epoch=self.epoch, reserve_serial=reserve_serial,
            quarantine=lambda service: self.state.quarantine(self.epoch, service),
            receiver_state=self.state, receiver_epoch=self.epoch, **kwargs)
        self._resources = self.service._construction_resources

    def _publish(self):
        state, collection, epoch = self.state, self.collection, self.epoch
        with state.lock:
            if not state.current(epoch):
                raise DiscoveryCancelled()
            state.reserve_serial(epoch, self.service.serial, collection)
            collection.add(epoch.device_id, self.service.serial, self.service)
            epoch.published = True
            identity = collection[epoch.device_id].identity
            self.owner = CooperativeReceiver(state, collection, identity, epoch, self.service,
                                             self.service.receiver_operations, self._resources)
        self.service.activate_receiver()
        with self.service._receiver_call():
            self.service._publish_dbus()
        self.service._construction_guard = None

    def retire(self):
        with self.state.lock:
            if self.owner is not None:
                self.owner.retire()
            else:
                self.epoch.cancelled.set()
                if self.state.epochs.get(self.epoch.device_id) is self.epoch:
                    self.state.retire(self.epoch.device_id)
                if self.service is not None:
                    self.service.receiver_operations.retire()
                    # Enrollment can fail after collection insertion.
                    if self.epoch.device_id in self.collection and self.collection[self.epoch.device_id].dbus is self.service:
                        del self.collection[self.epoch.device_id]
                self.epoch.published = False

    def drain(self):
        if self.owner is not None:
            released = self.owner.drain()
            if released:
                self.owner.release()
            return released
        released = self.service is None or release_device(self.service, rollback=True)
        with self.state.lock:
            if released:
                self.state.release_claim(self.epoch)
            elif self.service is not None:
                self.state.quarantine(self.epoch, self.service)
        return released

    def close(self):
        self.retire()
        return self.drain()
