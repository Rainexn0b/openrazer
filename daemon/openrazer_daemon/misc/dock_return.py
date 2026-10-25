# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit dock-to-receiver transfer, jointly owned by both lifecycle managers.

Every gate acquisition is dock slot THEN receiver. Both gates are released while
retired source settings (including queued jobs/Future callbacks) drain. A held
source claim, not a gap between detach/register, excludes competing constructors.
No default event selector, pairing, route switch, restore or legacy owner opt-in.
"""

from concurrent.futures import Future
from contextlib import contextmanager
import errno
import re
import threading

from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless
from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.device_lifecycle import DiscoveryCancelled, DiscoveryGeneration, release_device
from openrazer_daemon.misc.receiver_lifecycle import ReceiverLifecycle


def return_to_receiver(docks, identity, receivers, epoch, kwargs):
    """Validate/bookkeep only; all construction, queries and drains use a worker."""
    try:
        if (not isinstance(identity, DeviceIdentity) or not isinstance(receivers, ReceiverLifecycle)
                or receivers.state is not docks.state or receivers.collection is not docks.collection
                or not isinstance(epoch, DiscoveryGeneration)
                or not re.fullmatch(r'0003:1532:00E8\.[0-9A-F]{4}', epoch.device_id, re.ASCII)):
            raise ValueError('Reverse handover needs exact shared source/destination owners')
        with docks.state.lock:
            parent, child = docks._capture_setting(identity)
            if parent.returning is not None or parent.active is not None or parent.retiring or parent.receivers:
                raise OSError(errno.EBUSY, 'Dock discovery/cleanup/handover has not drained')
            if threading.current_thread() in child.setting_workers:
                raise RuntimeError('A source setting worker/callback cannot await its own handover')
            if (docks.state.claims.get(identity.serial) is not child.epoch or child.epoch.serial != identity.serial
                    or child.epoch in docks.state.quarantined):
                raise OSError(errno.ESTALE, 'Dock source does not own its exact serial claim')
            destination = receivers._reserve_return(epoch, kwargs)
            transfer = _DockReturn(docks, parent, child, identity, receivers, destination, kwargs)
            return transfer.start()
    except (OSError, ValueError, RuntimeError, TypeError) as error:
        return docks._failed(error)


class _DockReturn:
    def __init__(self, docks, parent, child, identity, receivers, destination, kwargs):
        self.docks, self.parent, self.child = docks, parent, child
        self.identity, self.receivers, self.destination = identity, receivers, destination
        self.state, self.kwargs = docks.state, kwargs
        self.future = Future()
        self.finished, self.cancelled = threading.Event(), threading.Event()
        self.surrendered = self.source_attempted = self.source_drained = False
        self.transferred = self.committed = False

    def start(self):
        # Shared lock held. Both managers own the same worker through completion
        # callbacks; shutdown of either manager can fence/join it safely.
        self.parent.active = self.destination.active = self.future
        self.parent.returning = self.destination.transfer = self
        worker = None
        try:
            worker = threading.Thread(target=self.run, name='razer-dock-return', daemon=True)
            self.docks._workers.add(worker)
            self.receivers._workers.add(worker)
            self.state.workers.add(worker)
            self.state.discovery_workers[self.destination.epoch] = worker
            worker.start()
        except BaseException as error:
            self._untrack(worker)
            if self.receivers._entries.get(self.destination.epoch) is self.destination:
                del self.receivers._entries[self.destination.epoch]
            self._finished()
            self.future.set_exception(error)
        return self.future

    def cancel(self):
        # Called under the shared lock by parent retirement. Once committed, the
        # returned receiver is independent of the former dock parent.
        with self.state.lock:
            if not self.committed:
                self.cancelled.set()
                self.destination.registration.retire()

    @contextmanager
    def gates(self):
        with self.state.gate(self.parent.identity.route.device_id + '/slot1'):
            with self.state.gate(self.destination.epoch.device_id):
                yield

    def _check(self):
        with self.state.lock:
            if (self.cancelled.is_set() or not self.docks._parent_current(self.parent)
                    or self.parent.returning is not self or self.receivers._stopping
                    or self.receivers._entries.get(self.destination.epoch) is not self.destination
                    or self.destination.retired or not self.state.current(self.destination.epoch)):
                raise DiscoveryCancelled()
            if not self.transferred and (self.destination.epoch.serial or self.destination.epoch.published
                                         or self.destination.epoch.device_id in self.docks.collection):
                raise OSError(errno.ESTALE, 'Unpublished receiver route was claimed before transfer')
            if not self.surrendered:
                if (self.docks._owned(self.parent, self.child) is not self.identity
                        or self.state.claims.get(self.identity.serial) is not self.child.epoch
                        or self.child.epoch in self.state.quarantined):
                    raise OSError(errno.ESTALE, 'Reverse source changed before surrender')
            elif self.transferred:
                if self.state.claims.get(self.identity.serial) is not self.destination.epoch:
                    raise OSError(errno.ESTALE, 'Transferred destination claim changed')
            elif self.state.claims.get(self.identity.serial) is not self.child.epoch:
                raise OSError(errno.ESTALE, 'Held source claim changed')

    def _prepare_and_fence(self):
        self._check()
        epoch, registration = self.destination.epoch, self.destination.registration
        if not RazerNagaV3ProWireless.match(epoch.device_id, epoch.sys_path):
            raise OSError(errno.ENODEV, 'Receiver control interface is absent')
        self._check()
        registration.prepare_return(self.identity.serial, **self.kwargs)
        self._check()
        registration.verify_prepared(self.identity.serial)
        with self.state.lock:
            self._check()
            self.docks._retire_child(self.parent)
            # This transaction exclusively owns drain/claim release until done.
            # Parent refresh/cleanup must not free the claim during the gap in gates.
            self.parent.retiring.remove(self.child)
            self.surrendered = True

    def _drain_source(self):
        self.source_attempted = True
        released = release_device(self.child, rollback=True, logger=self.docks.logger)
        with self.state.lock:
            if released:
                self.source_drained = True
                if self.state.quarantined.get(self.child.epoch) is self.child:
                    del self.state.quarantined[self.child.epoch]
            else:
                self.state.quarantine(self.child.epoch, self.child)
        if not released:
            raise OSError(errno.EBUSY, 'Reverse source cleanup remains quarantined')

    def _transfer_and_publish(self):
        self._check()
        self._drain_source()  # Does NOT release the source serial claim.
        self._check()
        registration = self.destination.registration
        registration.verify_prepared(self.identity.serial)
        with self.state.lock:
            self._check()
            epoch = self.destination.epoch
            if (not self.source_drained or self.child._construction_resources.callbacks or self.child.setting_jobs
                    or self.child.epoch in self.state.quarantined or epoch in self.state.quarantined
                    or epoch.serial or epoch.published or epoch.device_id in self.docks.collection
                    or self.identity.serial in self.docks.collection):
                raise OSError(errno.ESTALE, 'Reverse transfer no longer owns a drained source and unpublished destination')
            self.state.claims[self.identity.serial] = epoch
            epoch.serial, self.child.epoch.serial = self.identity.serial, ''
            self.transferred = True
        registration.publish_prepared()
        with self.state.lock:
            self._check()
            identity = registration.owner.identity
            registration.owner.check(identity.serial)
            self.destination.identity = identity
            self.committed = True
            self.docks.changed(True, identity)
            return identity

    def _rollback(self):
        # Gates held, no collection lock across cleanup. Do not retry a release
        # that already failed in construct_device or source drain in this request.
        with self.state.lock:
            self.receivers._retire(self.destination)
            quarantined = self.destination.epoch in self.state.quarantined
        if not quarantined:
            try:
                self.receivers._cleanup(self.destination)
            except Exception as error:
                self.docks.logger.warning('Could not release reverse destination: %s', error)
        if self.surrendered:
            if not self.source_attempted:
                try:
                    self._drain_source()
                except Exception as error:
                    self.docks.logger.warning('Could not release reverse source: %s', error)
            with self.state.lock:
                if self.source_drained:
                    self.state.release_claim(self.child.epoch)
                elif self.child not in self.parent.retiring:
                    self.parent.retiring.append(self.child)

    def _finished(self):
        if self.parent.active is self.future:
            self.parent.active = None
        if self.parent.returning is self:
            self.parent.returning = None
        if self.destination.active is self.future:
            self.destination.active = None
        if self.destination.transfer is self:
            self.destination.transfer = None
        self.finished.set()

    def _untrack(self, worker):
        if worker is not None and self.state.discovery_workers.get(self.destination.epoch) is worker:
            del self.state.discovery_workers[self.destination.epoch]
        self.docks._workers.discard(worker)
        self.receivers._workers.discard(worker)
        self.state.workers.discard(worker)

    def run(self):
        result, error = None, None
        try:
            with self.gates():
                if self.future.set_running_or_notify_cancel():
                    self._prepare_and_fence()
                else:
                    raise DiscoveryCancelled()
            # Queued setting jobs need the dock gate to reject their stale work.
            # Their Future callbacks must also finish before source resource drain.
            self.child.jobs_drained.wait()
            with self.gates():
                result = self._transfer_and_publish()
        except BaseException as caught:
            error = caught
            if self.child.retired:
                self.child.jobs_drained.wait()
            with self.gates():
                self._rollback()
        finally:
            with self.state.lock:
                self._finished()
            try:
                if not self.future.cancelled():
                    if error is None:
                        self.future.set_result(result)
                    else:
                        self.future.set_exception(error)
            finally:
                with self.state.lock:
                    self._untrack(threading.current_thread())
