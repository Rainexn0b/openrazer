# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit one-parent pairing composition, independent from settings discovery.

execute/close are worker-only. The external process owns the singleton, monitor
and registration worker before execute; USB/HID removal must call retire promptly.
No RazerDevice constructor, automatic child verifier, ordinary accessory command,
effect worker, persistence, receiver handover or remapping is enrolled here.
"""

import os
import stat
import threading

from openrazer_daemon.dbus_services.dock_pairing import PairingDockService
from openrazer_daemon.misc.device_lifecycle import DiscoveryGeneration
from openrazer_daemon.misc.dock_pairing import DockPairing
from openrazer_daemon.misc.dock_pairing_topology import PairingTopology
from openrazer_daemon.misc.dock_pairing_transport import PairingControl
from openrazer_daemon.misc.dock_pairing_types import PairingError, valid_serial
from openrazer_daemon.misc.dock_transport import _Sysfs
from openrazer_daemon.misc.receiver_handover import ReceiverOperations


class PairingDockRegistration:
    def __init__(self, state, collection, epoch, topology, publication):
        if (not isinstance(epoch, DiscoveryGeneration) or not isinstance(topology, PairingTopology)
                or not all(callable(getattr(publication, name, None)) for name in ('publish', 'unpublish'))):
            raise ValueError('Pairing needs exact lifecycle, physical inventory and owned native publication')
        self.state, self.collection, self.epoch = state, collection, epoch
        self.topology, self.publication = topology, publication
        self.serial = ''
        self.identity = self.service = self.owner = self._control = self._io = self._physical = None
        self.operations = ReceiverOperations(state)
        self._pins = ()
        self._started = self._active = self._retired = self._closed = False
        self._cleanup_error = None
        self._close_lock = threading.Lock()
        self._setup_thread = None
        self._setup_done = threading.Event()
        self._setup_done.set()

    def current(self):
        with self.state.lock:
            return (self._active and not self._retired and self.identity is not None and self.state.current(self.epoch)
                    and self.epoch.published and self.epoch.serial == self.serial
                    and self.state.claims.get(self.serial) is self.epoch
                    and self.epoch not in self.state.quarantined and self.epoch.device_id not in self.state.pending_retries
                    and self.collection.is_current(self.identity) and self.collection[self.serial].dbus is self.service)

    def _checkpoint(self):
        with self.state.lock:
            if self._retired or not self.state.current(self.epoch):
                raise PairingError('StaleRegistration')

    def _serial(self):
        self._checkpoint()
        descriptor = os.open('device_serial', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=self._pins[1])
        try:
            value = os.read(descriptor, 24)
        finally:
            os.close(descriptor)
        self._checkpoint()
        if not value.endswith(b'\n'):
            raise PairingError('NotReady')
        try:
            serial = value[:-1].decode('ascii')
        except UnicodeError:
            raise PairingError('NotReady') from None
        if not valid_serial(serial):
            raise PairingError('NotReady')
        return serial

    def _safe_topology(self):
        self._checkpoint()
        result = self.topology.check(self._physical, self._pins)
        self._checkpoint()
        return result

    def _kernel_api(self):
        for name in ('pairing_state', 'pairing_scan', 'pairing_select', 'pairing_reconcile'):
            self._checkpoint()
            try:
                info = os.stat(name, dir_fd=self._pins[1], follow_symlinks=False)
            except FileNotFoundError:
                raise PairingError('NotSupported') from None
            except OSError:
                raise PairingError('NotReady') from None
            if not stat.S_ISREG(info.st_mode):
                raise PairingError('NotSupported')

    def execute(self):
        with self.state.lock:
            if self._started or self._retired or not self.state.current(self.epoch):
                raise PairingError('StaleRegistration')
            self._started = True
            self._setup_thread = threading.current_thread()
            self._setup_done.clear()
        try:
            with self.state.gate(self.epoch.device_id):
                self._execute()
            return self.identity
        except BaseException:
            self.retire()
            try:
                self._cleanup()
            except BaseException:
                pass  # Retained sticky cleanup failure must not mask setup's primary.
            raise
        finally:
            self._setup_done.set()

    def _execute(self):
        self._checkpoint()
        with self.state.lock:
            if len(self.collection) or self.state.claims or self.state.quarantined:
                raise PairingError('Conflict')
        self._physical = self.topology.capture()
        if (self._physical.device_id != self.epoch.device_id or self._physical.paths[1] != self.epoch.sys_path):
            raise PairingError('StaleRegistration')
        for path in self._physical.paths:
            self._checkpoint()
            self._pins += (os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW),)
        self._safe_topology()
        self._kernel_api()  # Metadata only; never advertise absent kernel primitives.
        self.serial = self._serial()
        with self.state.lock:
            self._checkpoint()
            self.state.reserve_serial(self.epoch, self.serial, self.collection)
        self.service = PairingDockService.__new__(PairingDockService)
        PairingDockService.__init__(self.service, self, self.publication)
        with self.state.lock:
            self._checkpoint()
            self.collection.add(self.epoch.device_id, self.serial, self.service)
            self.identity = self.collection[self.serial].identity
            self.epoch.published = self._active = True
            self.operations.bind(self.current)
        self._io = _Sysfs(self.epoch.sys_path, self.serial, directory=os.dup(self._pins[1]))
        self._control = PairingControl(self.identity, lambda parent: parent is self.identity and self.current(), self._io)
        self.owner = DockPairing(self._control, self.operations.operation, self._safe_topology)
        self._safe_topology()
        if self._serial() != self.serial:
            raise PairingError('StaleRegistration')
        with self.operations.operation():
            self.service._publish_dbus()
        self._checkpoint()

    def retire(self):
        with self.state.lock:
            self._retired = True
            self._active = self.epoch.published = False
            self.epoch.cancelled.set()
            if self.state.epochs.get(self.epoch.device_id) is self.epoch:
                self.state.retire(self.epoch.device_id)
            self.operations.retire()
            if self.owner is not None:
                self.owner.retire()
            if self.service is not None and hasattr(self.service, 'replies'):
                self.service.replies.retire()
            if self.identity is not None and self.collection.is_current(self.identity):
                del self.collection[self.epoch.device_id]

    def _cleanup(self):
        with self._close_lock:
            if self._cleanup_error is not None:
                raise self._cleanup_error
            if self._closed:
                return True
            try:
                if self.owner is not None:
                    self.owner.close()  # Includes queued work and Future callbacks.
                elif self._control is not None:
                    self._control.close()
                elif self._io is not None:
                    self._io.close()
                self.operations.drain()
                if self.service is not None:
                    if hasattr(self.service, 'replies'):
                        self.service.replies.drain()
                    if hasattr(self.service, '_pending_object_path'):
                        self.service._unpublish_dbus()
                while self._pins:
                    os.close(self._pins[-1])
                    self._pins = self._pins[:-1]
            except BaseException:
                self._cleanup_error = PairingError('Unavailable')
                with self.state.lock:
                    self.state.quarantine(self.epoch, self)
                raise self._cleanup_error from None
            with self.state.lock:
                if self.state.quarantined.get(self.epoch) is self:
                    del self.state.quarantined[self.epoch]
                self.state.release_claim(self.epoch)
            self._closed = True
            return True

    def close(self):
        thread = threading.current_thread()
        with self.state.lock:
            if (thread in self.operations._threads
                    or (self.service is not None and hasattr(self.service, 'replies') and thread in self.service.replies._threads)
                    or (self.owner is not None and thread is self.owner._worker)):
                raise RuntimeError('Pairing work/reply cannot drain its own registration')
        if threading.current_thread() is self._setup_thread and not self._setup_done.is_set():
            raise RuntimeError('Pairing registration cannot drain its own setup')
        self.retire()
        self._setup_done.wait()
        return self._cleanup()
