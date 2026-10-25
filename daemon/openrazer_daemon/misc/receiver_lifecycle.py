# SPDX-License-Identifier: GPL-2.0-or-later

"""Opt-in asynchronous candidate ownership, sharing the daemon's route/claim maps.

Requests never do device I/O or wait for a gate/worker. Retirement is immediate;
only workers/external shutdown drain. No timers, implicit handover or legacy
receiver enrollment. The default daemon does not instantiate this coordinator.
"""

from concurrent.futures import Future
from dataclasses import dataclass
import errno
import logging
import threading

from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless
from openrazer_daemon.misc.device_lifecycle import DiscoveryCancelled, DiscoveryGeneration, release_device
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.receiver_candidate import CandidateReceiverRegistration


MAX_RECEIVER_REGISTRATIONS = 16


@dataclass(eq=False)
class _Entry:
    registration: CandidateReceiverRegistration
    active: object = None
    cleanup: object = None
    identity: object = None
    retired: bool = False
    transfer: object = None

    @property
    def epoch(self):
        return self.registration.epoch


class ReceiverLifecycle:
    def __init__(self, state, collection, *, logger=None):
        self.state, self.collection = state, collection
        self.logger = logger or logging.getLogger('razer.receiver')
        self._entries = {}
        self._workers = set()
        self._stopping = False

    @staticmethod
    def _result(value=None, error=None):
        future = Future()
        if error is None:
            future.set_result(value)
        else:
            future.set_exception(error)
        return future

    def owns(self, epoch):
        with self.state.lock:
            return epoch in self._entries

    def epoch_for_route(self, device_id):
        with self.state.lock:
            return next((epoch for epoch in self._entries if epoch.device_id == device_id), None)

    def identity(self, epoch):
        with self.state.lock:
            entry = self._entries.get(epoch)
            return None if entry is None else entry.identity

    def owner(self, identity):
        """Return only an exact, committed, live cooperative registration."""
        with self.state.lock:
            for entry in self._entries.values():
                if isinstance(identity, DeviceIdentity) and entry.identity is identity and not entry.retired:
                    owner = entry.registration.owner
                    owner.check(identity.serial)
                    return owner
        raise OSError(errno.ESTALE, 'Candidate receiver registration is not current')

    def register(self, epoch, **kwargs):
        with self.state.lock:
            if (not isinstance(epoch, DiscoveryGeneration) or self._stopping or not self.state.current(epoch)
                    or kwargs.get('device_path') != epoch.sys_path):
                return self._result(error=DiscoveryCancelled())
            entry = self._entries.get(epoch)
            if entry is not None:
                if entry.transfer is not None:
                    return self._result(error=OSError(errno.EBUSY, 'An explicit reverse handover owns this route'))
                if entry.retired:
                    return self._result(error=DiscoveryCancelled())
                if entry.active is not None:
                    return entry.active
                try:
                    return self._result(self.owner(entry.identity).identity)
                except OSError as error:
                    return self._result(error=error)
            if (epoch in self.state.discovery_workers or epoch.device_id in self.state.pending_retries
                    or epoch in self.state.quarantined or epoch.device_id in self.collection
                    or any(old.epoch.device_id == epoch.device_id for old in self._entries.values())
                    or len(self._workers) >= MAX_RECEIVER_REGISTRATIONS):
                return self._result(error=OSError(errno.EBUSY, 'Candidate receiver route or admission is already owned'))
            registration = CandidateReceiverRegistration.deferred(self.state, self.collection, epoch)
            entry = _Entry(registration)
            self._entries[epoch] = entry
            return self._spawn(entry, 'active', lambda: self._register(entry, kwargs), discovery=True)

    def _reserve_return(self, epoch, kwargs):
        # Shared lock held. Reserve a route, NOT a serial. A fully drained former
        # forward source can be forgotten without I/O; never evict a live owner.
        if (not isinstance(epoch, DiscoveryGeneration) or self._stopping or not self.state.current(epoch)
                or kwargs.get('device_path') != epoch.sys_path):
            raise DiscoveryCancelled()
        for previous in list(self._entries.values()):
            if previous.epoch.device_id != epoch.device_id:
                continue
            owner = previous.registration.owner
            if (previous.epoch is epoch or previous.active is not None or previous.cleanup is not None
                    or previous.transfer is not None or previous.epoch in self.state.discovery_workers
                    or self.state.current(previous.epoch) or owner is None or not owner.drained
                    or previous.epoch.serial or previous.epoch in self.state.quarantined):
                raise OSError(errno.EBUSY, 'Candidate receiver route has not drained')
            del self._entries[previous.epoch]
        if (epoch.serial or epoch.published or epoch.device_id in self.collection
                or epoch in self.state.discovery_workers or epoch.device_id in self.state.pending_retries
                or epoch in self.state.quarantined or len(self._workers) >= MAX_RECEIVER_REGISTRATIONS):
            raise OSError(errno.EBUSY, 'Reverse destination is already owned or admission is full')
        entry = _Entry(CandidateReceiverRegistration.deferred(self.state, self.collection, epoch))
        self._entries[epoch] = entry
        return entry

    def _spawn(self, entry, attribute, action, discovery=False):
        # Shared lock held; own bookkeeping before start and through callbacks.
        future = Future()
        setattr(entry, attribute, future)

        def finished():
            if getattr(entry, attribute) is future:
                setattr(entry, attribute, None)

        def run():
            result, error = None, None
            try:
                with self.state.gate(entry.epoch.device_id):
                    if future.set_running_or_notify_cancel():
                        result = action()
                    else:
                        with self.state.lock:
                            self._retire(entry)
                        self._cleanup(entry)
            except BaseException as caught:
                error = caught
            finally:
                with self.state.lock:
                    finished()
                try:
                    if not future.cancelled():
                        if error is None:
                            future.set_result(result)
                        else:
                            future.set_exception(error)
                finally:
                    with self.state.lock:
                        if self.state.discovery_workers.get(entry.epoch) is threading.current_thread():
                            del self.state.discovery_workers[entry.epoch]
                        self._workers.discard(threading.current_thread())
                        self.state.workers.discard(threading.current_thread())

        worker = None
        try:
            worker = threading.Thread(target=run, name='razer-receiver-lifecycle', daemon=True)
            self._workers.add(worker)
            self.state.workers.add(worker)
            if discovery:
                self.state.discovery_workers[entry.epoch] = worker
            worker.start()
        except BaseException as error:
            finished()
            self._workers.discard(worker)
            self.state.workers.discard(worker)
            if self.state.discovery_workers.get(entry.epoch) is worker:
                self.state.discovery_workers.pop(entry.epoch, None)
            if discovery:
                self._entries.pop(entry.epoch, None)  # No transaction ran or acquired resources.
            future.set_exception(error)
        return future

    def _register(self, entry, kwargs):
        try:
            if not RazerNagaV3ProWireless.match(entry.epoch.device_id, entry.epoch.sys_path):
                raise OSError(errno.ENODEV, 'Candidate receiver control interface is absent')
            entry.registration.execute(**kwargs)
        except BaseException:
            # The transaction has already rolled back. Do not silently retry a
            # failed cleanup; retain ownership for explicit detach/shutdown.
            with self.state.lock:
                self._retire(entry)
                if entry.epoch not in self.state.quarantined:
                    self._entries.pop(entry.epoch, None)
            raise
        with self.state.lock:
            if not entry.retired and not self._stopping and self.state.current(entry.epoch):
                entry.identity = entry.registration.owner.identity
                return entry.identity
            self._retire(entry)
        self._cleanup(entry)
        raise DiscoveryCancelled()

    def _retire(self, entry):
        entry.retired = True
        if entry.transfer is not None:
            entry.transfer.cancelled.set()
        entry.registration.retire()

    def detach(self, epoch):
        """Exact-epoch fence now, query-free cleanup on an owned worker."""
        with self.state.lock:
            entry = self._entries.get(epoch)
            if entry is None:
                return self._result()
            self._retire(entry)
            if entry.cleanup is not None:
                return entry.cleanup
            if self._stopping:
                return self._result(error=DiscoveryCancelled())
            return self._spawn(entry, 'cleanup', lambda: self._cleanup(entry))

    def _cleanup(self, entry):
        registration = entry.registration
        # construct_device may have quarantined an incompletely constructed raw
        # service before the transaction could assign service/owner. That exact
        # epoch belongs to this entry; retry only its query-free resource ledger.
        with self.state.lock:
            retained = self.state.quarantined.get(entry.epoch) if registration.service is None else None
        if retained is not None:
            if not release_device(retained, rollback=True, logger=self.logger):
                raise OSError(errno.EBUSY, 'Candidate construction resources remain quarantined')
            with self.state.lock:
                if self.state.quarantined.get(entry.epoch) is retained:
                    del self.state.quarantined[entry.epoch]
        if not registration.drain():
            raise OSError(errno.EBUSY, 'Candidate receiver cleanup remains quarantined')
        with self.state.lock:
            if self._entries.get(entry.epoch) is entry:
                del self._entries[entry.epoch]

    def begin_close(self):
        """I/O-free fence before the daemon snapshots/joins shared workers."""
        with self.state.lock:
            self._stopping = True
            for entry in self._entries.values():
                self._retire(entry)

    def close(self):
        with self.state.lock:
            if threading.current_thread() in self._workers:
                raise RuntimeError('Candidate shutdown cannot drain its own worker/callback')
            self.begin_close()
            workers = list(self._workers)
        for worker in workers:
            worker.join()
        complete = True
        with self.state.lock:
            entries = list(self._entries.values())
        for entry in entries:
            with self.state.gate(entry.epoch.device_id):
                try:
                    self._cleanup(entry)
                except Exception as error:
                    self.logger.warning('Could not drain candidate receiver: %s', error)
                    complete = False
        return complete
