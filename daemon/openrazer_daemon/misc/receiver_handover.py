# SPDX-License-Identifier: GPL-2.0-or-later

"""Opt-in, exact-registration receiver surrender. Never infer opt-in from PID.

The source owner must put ALL dispatch and background operations through its
ReceiverOperations from the start of its published lifetime. This cannot be
retrofit to an already-running legacy receiver. Supplied cleanup callbacks must
be query-free; normal RazerDevice.close() is deliberately never called here.
No existing production receiver is enrolled by this module.
"""

from contextlib import contextmanager
import errno
import logging
import re
import threading

from openrazer_daemon.misc.device_lifecycle import ConstructionResources, release_device
from openrazer_daemon.misc.device_identity import DeviceIdentity


def _stale():
    return OSError(errno.ESTALE, 'Cooperative receiver registration was retired or replaced')


class ReceiverOperations:
    """I/O-free admission/retirement; drain only outside collection locks.

    Bind exactly once, before admitting published work. Nested operations count
    independently; retirement rejects even nested/re-entrant late operations.
    The owner must not wait for drain from inside one of its own operations.
    """

    def __init__(self, state):
        self.state = state
        self._current = None
        self._retired = False
        self._active = 0
        self._threads = {}
        self._drained = threading.Event()
        self._drained.set()

    def bind(self, current):
        with self.state.lock:
            if self._current is not None or self._retired or not callable(current):
                raise ValueError('Receiver operations must be bound exactly once')
            self._current = current

    @contextmanager
    def operation(self):
        thread = threading.current_thread()
        with self.state.lock:
            if self._retired or self._current is None or not self._current():
                raise _stale()
            self._active += 1
            self._threads[thread] = self._threads.get(thread, 0) + 1
            self._drained.clear()
        try:
            yield
        finally:
            with self.state.lock:
                self._active -= 1
                self._threads[thread] -= 1
                if not self._threads[thread]:
                    del self._threads[thread]
                if not self._active:
                    self._drained.set()

    def retire(self):
        with self.state.lock:
            self._retired = True

    def checkpoint(self):
        """Reject new I/O outside an admitted operation or after retirement."""
        with self.state.lock:
            if (self._retired or threading.current_thread() not in self._threads
                    or self._current is None or not self._current()):
                raise _stale()

    def drain(self):
        with self.state.lock:
            if not self._retired:
                raise RuntimeError('Receiver work must be retired before drain')
            if threading.current_thread() in self._threads:
                raise RuntimeError('Receiver operation cannot drain itself')
        self._drained.wait()


class CooperativeReceiver:
    """Trusted source-owner enrollment, not authorization from saved metadata.

    Use the daemon's exact state/collection/epoch/service and its never-before-bound
    operations fence. Cleanup is an explicitly query-free ledger of background
    services/resources; unpublication and operation draining are owned here.
    Caller holds the shared lock when binding/enrolling a published registration.
    """

    def __init__(self, state, collection, identity, epoch, service, operations, cleanup, logger=None):
        self.state, self.collection = state, collection
        self._identity, self._epoch, self._service = identity, epoch, service
        self._operations = operations
        self.logger = logger or logging.getLogger('razer.handover')
        self._retired = False
        self._cleanup = cleanup
        self._construction_resources = ConstructionResources()
        with state.lock:
            if not isinstance(identity, DeviceIdentity):
                raise ValueError('Receiver enrollment needs an exact registered identity')
            route = identity.route
            if (route.parent_serial is not None or route.slot != 0
                    or not re.fullmatch(r'0003:1532:00E8\.[0-9A-F]{4}', route.device_id, re.ASCII)
                    or type(identity.serial) is not str or not re.fullmatch(r'[A-Z0-9]{1,22}', identity.serial, re.ASCII)
                    or type(identity.generation) is not int or not 1 <= identity.generation < (1 << 64)
                    or not isinstance(operations, ReceiverOperations) or operations.state is not state
                    or not isinstance(cleanup, ConstructionResources) or not self._current()):
                raise ValueError('Only the exact live, cooperatively fenced original receiver can enroll')
            operations.bind(self._current)
            self._construction_resources.own(self._close_resources)
            self._construction_resources.own(service._unpublish_dbus)
            self._construction_resources.own(operations.drain)

    @property
    def identity(self):
        return self._identity

    @property
    def epoch(self):
        return self._epoch

    @property
    def service(self):
        return self._service

    @property
    def operations(self):
        return self._operations

    def _current(self):
        # Shared lock held by operation admission/enrollment/begin.
        return (not self._retired and self.collection.is_current(self.identity)
                and self.collection[self.identity.serial].dbus is self.service
                and self.state.current(self.epoch) and self.epoch.published
                and self.epoch.device_id == self.identity.route.device_id
                and self.state.claims.get(self.identity.serial) is self.epoch
                and self.epoch.serial == self.identity.serial
                and self.epoch not in self.state.quarantined
                and self.epoch.device_id not in self.state.pending_retries)

    def check(self, serial):
        with self.state.lock:
            if self.identity.serial != serial or not self._current():
                raise _stale()

    def begin(self, serial):
        with self.state.lock:
            self.check(serial)
            self.retire()
            # Keep the original claim while operations/unpublication drain and
            # the destination is reverified. No gap allows another constructor.

    def retire(self):
        """I/O-free exact-record removal, also safe after an external retirement."""
        with self.state.lock:
            self._retired = True
            self.operations.retire()
            self.epoch.cancelled.set()
            self.epoch.published = False
            if self.state.epochs.get(self.epoch.device_id) is self.epoch:
                self.state.retire(self.epoch.device_id)
            if self.collection.is_current(self.identity):
                del self.collection[self.identity.route.device_id]

    def _close_resources(self):
        if not self._cleanup.close(self.logger):
            raise OSError(errno.EBUSY, 'Receiver resources did not drain')

    @property
    def drained(self):
        return self._retired and not self._construction_resources.callbacks

    def drain(self):
        # Caller owns source gate. Do not invoke ordinary device close: it reads
        # DPI and changes mode on legacy receivers, including disconnected ones.
        if not self._retired:
            raise RuntimeError('Receiver must surrender before cleanup')
        self.operations.drain()  # Fail before any cleanup if called re-entrantly.
        released = release_device(self, rollback=True, logger=self.logger)
        with self.state.lock:
            if released:
                if self.state.quarantined.get(self.epoch) is self:
                    del self.state.quarantined[self.epoch]
            else:
                self.state.quarantine(self.epoch, self)
        return released

    def transfer(self, destination):
        with self.state.lock:
            serial = self.identity.serial
            if (not self.drained or not self.state.current(destination) or destination.serial
                    or destination.published or destination in self.state.quarantined
                    or not re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}/slot1', destination.device_id, re.ASCII)
                    or destination.device_id in self.collection
                    or serial in self.collection or self.state.claims.get(serial) is not self.epoch
                    or self.epoch in self.state.quarantined):
                raise _stale()
            self.state.claims[serial] = destination
            destination.serial = serial
            self.epoch.serial = ''

    def release(self):
        with self.state.lock:
            if not self.drained:
                raise OSError(errno.EBUSY, 'Receiver cleanup remains owned')
            self.state.release_claim(self.epoch)
