# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit owned physical dock candidate, not a registry/discovery entry.

Only the physical dock's existing APIs are inherited. No child discovery,
pairing, mouse relay, restore or event loop starts here. The caller owns the
registration worker and physical route gate through execute/drain; retire is
bookkeeping-only. Ordinary RazerMouseDockPro construction remains unchanged.
"""

from contextlib import contextmanager
import errno
from functools import wraps
import logging
import os
from pathlib import Path
import re
import threading

from openrazer_daemon.hardware.accessory import RazerMouseDockPro
from openrazer_daemon.hardware.device_base import DeviceNotReadyError
from openrazer_daemon.misc.candidate_rpc import CandidateRPC, add_async_method
from openrazer_daemon.misc.device_lifecycle import ConstructionResources, DiscoveryCancelled, construct_device, own_cleanup, release_device
from openrazer_daemon.misc.dock_transport import DockControl, _Sysfs
from openrazer_daemon.misc.receiver_handover import ReceiverOperations


def _fenced(function):
    @wraps(function)
    def call(self, *args, **kwargs):
        with self._dock_call():
            return function(self, *args, **kwargs)
    return call


class _DockOperations(ReceiverOperations):
    # The admission primitive is role-neutral. A dock owner is deliberately NOT
    # a CooperativeReceiver and cannot enroll through its receiver-only contract.
    def __init__(self, state, service):
        super().__init__(state)
        self.service = service

    def retire(self):
        with self.state.lock:
            super().retire()
            self.service._request_dock_stop()

    def drain(self):
        super().drain()
        self.service._dock_rpc.drained.wait()


class CandidateMouseDockPro(RazerMouseDockPro):
    """Separate candidate with admitted RPCs and query-free pinned cleanup."""
    DEVICE_ROLE = 'candidate'
    _dbus_class_table: dict
    _construction_resources: ConstructionResources

    def __init__(self, *args, dock_state, dock_epoch, **kwargs):
        if not isinstance(getattr(self, '_construction_resources', None), ConstructionResources) or not getattr(self, '_defer_dbus_registration', False):
            raise ValueError('Candidate dock must use owned deferred construction')
        self._dock_state, self._dock_epoch = dock_state, dock_epoch
        self._dock_stage = 'constructing'
        self._dock_thread = threading.current_thread()
        self._dock_stopped = threading.Event()
        self._dock_directory = None
        self._dock_rpc = CandidateRPC(self, dock_state, lambda: self._dock_call(),
                                      lambda: self._dock_stage == 'active' and not self._dock_stopped.is_set(),
                                      lambda: self._dock_operations._current is not None and self._dock_operations._current(),
                                      label='Dock', worker_name='razer-dock-rpc')
        self._dock_operations = _DockOperations(dock_state, self)
        self._device_mode_lock = threading.RLock()
        path = Path(kwargs['device_path'])
        if (path.name != dock_epoch.device_id or str(path) != dock_epoch.sys_path
                or not re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}', path.name, re.ASCII)):
            raise ValueError('Candidate dock needs an exact physical control-interface path')
        self._dock_checkpoint()
        self._dock_directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        own_cleanup(self, self._close_dock_directory)
        own_cleanup(self, self._request_dock_stop)
        self._dock_serial = self._read_dock_serial()
        kwargs['device_path'] = f'/proc/self/fd/{self._dock_directory}'
        super().__init__(*args, **kwargs)
        self._dock_checkpoint()
        self._dock_stage = 'unbound'

    def _dock_checkpoint(self):
        if self._dock_stage == 'constructing' and threading.current_thread() is self._dock_thread:
            with self._dock_state.lock:
                if self._dock_stopped.is_set() or not self._dock_state.current(self._dock_epoch):
                    raise DiscoveryCancelled()
        else:
            self._dock_operations.checkpoint()

    @contextmanager
    def _dock_call(self):
        if self._dock_stage == 'constructing' and threading.current_thread() is self._dock_thread:
            self._dock_checkpoint()
            yield
            self._dock_checkpoint()
            return
        if self._dock_stage not in ('activating', 'active') or (
                self._dock_stage == 'activating' and threading.current_thread() is not self._dock_thread):
            raise DiscoveryCancelled()
        with self._dock_operations.operation():
            yield
            self._dock_operations.checkpoint()

    def _read_dock_serial(self):
        self._dock_checkpoint()
        descriptor = os.open('device_serial', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=self._dock_directory)
        try:
            with os.fdopen(descriptor, 'rb') as stream:
                descriptor = None
                value = stream.read(24)
        finally:
            if descriptor is not None:
                os.close(descriptor)
        self._dock_checkpoint()
        if not re.fullmatch(rb'[A-Z0-9]{1,22}\n', value, re.ASCII):
            raise DeviceNotReadyError(errno.EAGAIN, 'Candidate dock serial is not ready')
        return value[:-1].decode('ascii')

    def activate_dock(self):
        """After exact owner binding; no automatic persistence or mouse commands."""
        if self._dock_stage != 'unbound':
            raise DiscoveryCancelled()
        self._dock_thread = threading.current_thread()
        self._dock_stage = 'activating'
        with self._dock_call():
            if self._read_dock_serial() != self._dock_serial:
                raise DeviceNotReadyError(errno.ESTALE, 'Dock serial changed during registration')
            if self.DRIVER_MODE:
                self.set_device_mode(3, 0)
                if self.get_device_mode() != '3:0':
                    raise DeviceNotReadyError(errno.EAGAIN, 'Candidate dock driver mode did not verify')
            if self._read_dock_serial() != self._dock_serial:
                raise DeviceNotReadyError(errno.ESTALE, 'Dock serial changed during mode verification')
            self._dock_stage = 'active'

    def _request_dock_stop(self):
        self._dock_stopped.set()
        self._dock_stage = 'retired'
        self._dock_rpc.cancel_replies()

    def create_dock_control(self, parent, current):
        """Give child sessions their own pin, never reopen a reusable pathname."""
        io = None
        try:
            with self._dock_call():
                if parent is not self._parent.identity or self._read_dock_serial() != parent.serial:
                    raise OSError(errno.ESTALE, 'Dock parent changed before session creation')
                io = _Sysfs(self._dock_epoch.sys_path, parent.serial, directory=os.dup(self._dock_directory))
                control = DockControl(self._dock_epoch.sys_path, parent, current, io=io)
            return control
        except BaseException:
            if io is not None:
                io.close()
            raise

    def open_dock_notification(self, name='mouse_connected'):
        """Worker-only passive attribute FD, independently owned by the watcher."""
        if name not in ('mouse_connected', 'mouse_dpi_observation'):
            raise ValueError('Unsupported passive dock notification')
        descriptor = None
        try:
            with self._dock_call():
                descriptor = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=self._dock_directory)
            return descriptor
        except BaseException:
            if descriptor is not None:
                os.close(descriptor)
            raise

    def _close_dock_directory(self):
        directory, self._dock_directory = self._dock_directory, None
        if directory is not None:
            os.close(directory)

    def get_driver_path(self, driver_filename):
        self._dock_checkpoint()
        if not isinstance(driver_filename, str) or '/' in driver_filename or driver_filename in ('', '.', '..'):
            raise ValueError('Dock attribute must be a single filename')
        return super().get_driver_path(driver_filename)

    @_fenced
    def get_serial(self):
        return self._dock_serial

    def set_device_mode(self, mode_id, param):
        if self._dock_stage == 'constructing':
            self._dock_checkpoint()
            return  # Preserve intent, defer physical mode until owner enrollment.
        with self._dock_call():
            return super().set_device_mode(mode_id, param)

    def restore_brightness(self):
        if self._dock_stage != 'constructing':
            with self._dock_call():
                return super().restore_brightness()

    def restore_dpi_poll_rate(self):
        # A physical dock is not a mouse; never import mouse restore helpers.
        return None

    def restore_effect(self):
        if self._dock_stage != 'constructing':
            with self._dock_call():
                return super().restore_effect()

    get_device_mode = _fenced(RazerMouseDockPro.get_device_mode)
    suspend_device = _fenced(RazerMouseDockPro.suspend_device)
    resume_device = _fenced(RazerMouseDockPro.resume_device)
    disable_brightness = _fenced(RazerMouseDockPro.disable_brightness)
    set_persistence = _fenced(RazerMouseDockPro.set_persistence)
    _set_custom_effect = _fenced(RazerMouseDockPro._set_custom_effect)
    _set_key_row = _fenced(RazerMouseDockPro._set_key_row)

    def notify(self, message):
        try:
            with self._dock_call():
                return super().notify(message)
        except OSError as error:
            if error.errno not in (errno.ECANCELED, errno.ESTALE):
                raise

    def add_dbus_method(self, interface_name, function_name, function, in_signature=None, out_signature=None, byte_arrays=False):
        add_async_method(self, interface_name, function_name, function, in_signature, out_signature, byte_arrays,
                         operation='_dock_call', dispatch='_dispatch_dock')

    def _dispatch_dock(self, callback, args, kwargs, reply, failure, out_signature):
        self._dock_rpc.dispatch(callback, args, kwargs, reply, failure, out_signature)

    def close(self):
        operations = getattr(self, '_dock_operations', None)
        if operations is not None:
            operations.retire()
            operations.drain()
        resources = getattr(self, '_construction_resources', None)
        if isinstance(resources, ConstructionResources):
            if not resources.close(getattr(self, 'logger', logging.getLogger('razer.dock'))):
                raise OSError(errno.EBUSY, 'Candidate dock cleanup remains owned')
        self._is_closed = True


class CandidateDockRegistration:
    """I/O-free allocation; caller owns a worker/physical route gate to execute.

    This is not a ReceiverLifecycle or CooperativeReceiver: physical dock owners
    cannot be supplied as forward sources or reverse receiver destinations.
    Retire under the shared lock; drain externally and without collection locks.
    Failed resource callbacks/claims remain owned for explicit cleanup retries.
    """

    def __init__(self, state, collection, epoch):
        self.state, self.collection, self.epoch = state, collection, epoch
        self.service = self.identity = None
        self._raw = None
        self._started = self._retired = False
        self._resources = ConstructionResources()

    def _current(self):
        return (not self._retired and self.identity is not None and self.collection.is_current(self.identity)
                and self.collection[self.identity.serial].dbus is self.service and self.state.current(self.epoch)
                and self.epoch.published and self.epoch.device_id == self.identity.route.device_id
                and self.state.claims.get(self.identity.serial) is self.epoch and self.epoch.serial == self.identity.serial
                and self.epoch not in self.state.quarantined and self.epoch.device_id not in self.state.pending_retries)

    def execute(self, **kwargs):
        with self.state.lock:
            if self._started or self._retired or not self.state.current(self.epoch) or kwargs.get('device_path') != self.epoch.sys_path:
                raise DiscoveryCancelled()
            self._started = True
        try:
            if not RazerMouseDockPro.match(self.epoch.device_id, self.epoch.sys_path):
                raise OSError(errno.ENODEV, 'Candidate dock control interface is absent')
            self.service = construct_device(
                CandidateMouseDockPro, epoch=self.epoch, dock_state=self.state, dock_epoch=self.epoch,
                reserve_serial=lambda serial: self.state.reserve_serial(self.epoch, serial, self.collection),
                quarantine=self._retain_raw, publication=getattr(self.state, 'candidate_publication', None), **kwargs)
            self._resources.own(self._close_resources)
            self._resources.own(self.service._unpublish_dbus)
            self._resources.own(self.service._dock_operations.drain)
            with self.state.lock:
                if self._retired or not self.state.current(self.epoch):
                    raise DiscoveryCancelled()
                self.state.reserve_serial(self.epoch, self.service.serial, self.collection)
                self.collection.add(self.epoch.device_id, self.service.serial, self.service)
                self.identity = self.collection[self.epoch.device_id].identity
                self.epoch.published = True
                self.service._dock_operations.bind(self._current)
            self.service.activate_dock()
            with self.service._dock_call():
                self.service._publish_dbus()
            with self.state.lock:
                if not self._current():
                    raise DiscoveryCancelled()
                self.service._construction_guard = None
                return self.identity
        except BaseException:
            self.retire()
            if self.service is not None:
                self.drain()
            else:
                self.state.release_claim(self.epoch)  # Never release a quarantined constructor's claim.
            raise

    def retire(self):
        with self.state.lock:
            self._retired = True
            self.epoch.cancelled.set()
            self.epoch.published = False
            if self.state.epochs.get(self.epoch.device_id) is self.epoch:
                self.state.retire(self.epoch.device_id)
            if self.service is not None:
                self.service._dock_operations.retire()
                if self.identity is not None and self.collection.is_current(self.identity):
                    del self.collection[self.epoch.device_id]

    def _retain_raw(self, service):
        with self.state.lock:
            self._raw = service
            if self.epoch not in self.state.quarantined:
                self.state.quarantine(self.epoch, service)

    def _close_resources(self):
        if not release_device(self.service, rollback=True):
            raise OSError(errno.EBUSY, 'Candidate dock resources did not drain')

    def drain(self):
        if not self._retired:
            raise RuntimeError('Candidate dock must retire before drain')
        if self.service is not None:
            self.service._dock_operations.drain()  # Preflight before any unpublication or pin close.
            released = release_device(self, rollback=True)
        else:
            released = self._raw is None or release_device(self._raw, rollback=True)
        with self.state.lock:
            if released:
                retained = self.state.quarantined.get(self.epoch)
                if retained is self or (self._raw is not None and retained is self._raw):
                    del self.state.quarantined[self.epoch]
                self.state.release_claim(self.epoch)
                released = self.epoch not in self.state.quarantined
            elif self.service is not None:
                retained = self.state.quarantined.get(self.epoch)
                if retained is None or retained is self:
                    self.state.quarantine(self.epoch, self)
        return released

    @property
    def _construction_resources(self):
        return self._resources

    def close(self):
        self.retire()
        return self.drain()
