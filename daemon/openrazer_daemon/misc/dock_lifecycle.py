# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit, worker-owned dock registration. Not wired to production discovery.

Share the daemon's DeviceLifecycle and DeviceCollection, not a second serial map.
Factories must construct unpublished, I/O-free services; only this coordinator
may publish them. Public requests return Futures, never perform device I/O or
join a worker. close() is a blocking shutdown drain, called outside collection
locks. There are no refresh timers, automatic retries or pairing. Handover is
explicit and requires a cooperatively fenced source, never a legacy PID guess.
"""

from concurrent.futures import Future
from dataclasses import dataclass, field
import errno
import logging
import threading
from types import SimpleNamespace

from openrazer_daemon.misc.device_identity import DeviceRoute
from openrazer_daemon.misc.device_lifecycle import ConstructionResources, DiscoveryCancelled, release_device
from openrazer_daemon.misc.dock_settings import DockSettingsStore
from openrazer_daemon.misc.dock_transport import DockControl, DockDisconnectedError, DockSetting, validate_values
from openrazer_daemon.misc.receiver_handover import CooperativeReceiver


MAX_DOCK_SETTING_JOBS = 16


def _drained_event():
    event = threading.Event()
    event.set()
    return event


@dataclass(eq=False)
class _Child:
    epoch: object
    target: object
    session: object = None
    service: object = None
    identity: object = None
    available: bool = False
    retired: bool = False
    setting_jobs: int = 0
    dpi_sequence: int = 0
    dpi_rebase: bool = False
    setting_workers: set = field(default_factory=set)
    jobs_drained: threading.Event = field(default_factory=_drained_event)
    _construction_resources: ConstructionResources = field(default_factory=ConstructionResources)


@dataclass(eq=False)
class _Parent:
    identity: object
    path: str
    control: object = None
    child: object = None
    active: object = None
    cleanup: object = None
    retired: bool = False
    retiring: list = field(default_factory=list)
    receivers: list = field(default_factory=list)
    returning: object = None


class DockLifecycle:
    def __init__(self, state, collection, child_factory, *, control_factory=DockControl, logger=None, settings=None, changed=None, dpi_announcements=False):
        self.state = state
        self.collection = collection
        self._child_factory = child_factory
        self._control_factory = control_factory
        self.logger = logger or logging.getLogger('razer.dock')
        self._parents = {}
        self._workers = set()
        self._stopping = False
        self._settings = DockSettingsStore() if settings is None else settings
        self._changed = changed
        self.dpi_announcements = None
        if dpi_announcements:
            from openrazer_daemon.misc.dock_dpi import DockDPIAnnouncements
            self.dpi_announcements = DockDPIAnnouncements(self)

    def changed(self, added, identity):
        # Hook is bookkeeping-only, called under the shared lock. Consumers may
        # queue exact-identity signals, never I/O, callbacks or synchronous drains.
        if self._changed is not None:
            self._changed(added, identity)

    def owns(self, epoch):
        with self.state.lock:
            return any(epoch is child.epoch for entry in self._parents.values()
                       for child in [entry.child, *entry.retiring, None if entry.returning is None else entry.returning.child]
                       if child is not None)

    @property
    def settings(self):
        return self._settings

    @staticmethod
    def _failed(error):
        future = Future()
        future.set_exception(error)
        return future

    def _parent_current(self, entry):
        with self.state.lock:
            return (not self._stopping and not self.state.stopping and not entry.retired
                    and self._parents.get(entry.identity.route.device_id) is entry
                    and self.collection.is_current(entry.identity))

    def _owned(self, entry, child):
        with self.state.lock:
            if (self._parent_current(entry) and entry.child is child and not child.retired
                    and self.state.current(child.epoch) and child.epoch.published
                    and child.identity is not None and self.collection.is_current(child.identity)):
                return child.identity
            return None

    def _ready(self, entry, child):
        with self.state.lock:
            return self._owned(entry, child) if child.available else None

    def _check(self, entry):
        if not self._parent_current(entry):
            raise DiscoveryCancelled()

    def refresh(self, parent, path):
        """One explicit discovery request; concurrent requests coalesce, no loop."""
        return self._request_refresh(parent, path)

    def handover(self, parent, path, receiver):
        """Explicit receiver-to-dock surrender; no automatic collision eviction."""
        if not isinstance(receiver, CooperativeReceiver) or receiver.state is not self.state or receiver.collection is not self.collection:
            return self._failed(ValueError('Handover needs the exact cooperative source owner'))
        with self.state.lock:
            try:
                receiver.check(receiver.identity.serial)
            except OSError as error:
                return self._failed(error)
            return self._request_refresh(parent, path, receiver)

    def return_to_receiver(self, identity, receivers, epoch, **kwargs):
        """Explicit, held-claim reverse transfer; never infer a return from PID."""
        from openrazer_daemon.misc.dock_return import return_to_receiver
        return return_to_receiver(self, identity, receivers, epoch, kwargs)

    def _request_refresh(self, parent, path, receiver=None):
        with self.state.lock:
            if self._stopping or self.state.stopping or not self.collection.is_current(parent):
                return self._failed(DiscoveryCancelled())
            key = parent.route.device_id
            entry = self._parents.get(key)
            if entry is None:
                entry = _Parent(parent, str(path))
                self._parents[key] = entry
            elif entry.identity is not parent or entry.path != str(path) or entry.retired:
                return self._failed(OSError(errno.EBUSY, 'Previous dock registration has not drained'))
            if entry.returning is not None:
                return self._failed(OSError(errno.EBUSY, 'An explicit reverse handover is active'))
            if entry.active is not None:
                if receiver is not None:
                    return self._failed(OSError(errno.EBUSY, 'Another discovery/handover request is active'))
                return entry.active
            return self._spawn(entry, 'active', lambda current: self._refresh(current, receiver))

    def _spawn(self, entry, attribute, action, *, before=None):
        # Caller holds the shared lock. The worker cannot enter I/O until it has
        # left that lock. Own it before start, and through Future callbacks.
        future = Future()
        setattr(entry, attribute, future)

        def finished():
            if getattr(entry, attribute) is future:
                setattr(entry, attribute, None)
        return self._start_worker(entry, future, action, finished, before=before)

    def _start_worker(self, entry, future, action, finished, released=None, *, before=None, admitted=None):
        # Caller holds the shared lock. finished clears coalescing bookkeeping;
        # released frees admission only after Future callbacks. Both are I/O-free
        # and run under that lock, including thread construction/start failures.
        def run():
            result, error = None, None
            try:
                if future.set_running_or_notify_cancel():
                    if before is not None:
                        before()  # External drain only, before taking the route gate.
                    with self.state.gate(entry.identity.route.device_id + '/slot1'):
                        result = action(entry)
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
                        if released is not None:
                            released()
                        self._workers.discard(threading.current_thread())
                        self.state.workers.discard(threading.current_thread())

        try:
            worker = threading.Thread(target=run, name='razer-dock-lifecycle', daemon=True)
        except BaseException as error:
            finished()
            if released is not None:
                released()
            future.set_exception(error)
            return future
        self._workers.add(worker)
        self.state.workers.add(worker)
        try:
            if admitted is not None:
                admitted(worker)
            worker.start()
        except BaseException as error:
            self._workers.discard(worker)
            self.state.workers.discard(worker)
            finished()
            if released is not None:
                released()
            future.set_exception(error)
        return future

    def _retire_child(self, entry):
        # Shared lock held. Fence/detach only; never wait or unpublish here.
        child = entry.child
        if child is None:
            return
        entry.child = None
        child.retired, child.available = True, False
        child.epoch.cancelled.set()
        child.epoch.published = False
        if self.state.epochs.get(child.epoch.device_id) is child.epoch:
            self.state.retire(child.epoch.device_id)
        if child.session is not None:
            child.session.retire()
        retire_settings = getattr(child.service, 'retire_settings', None)
        if callable(retire_settings):
            retire_settings()  # Cancel queued GLib replies, never wait under this lock.
        if child.identity is not None and self.collection.is_current(child.identity):
            del self.collection[child.identity.route.device_id]
            self.changed(False, child.identity)
        if child.identity is not None:
            self.settings.invalidate(child.identity)
        entry.retiring.append(child)

    def _drain_children(self, entry):
        # Parent gate held, shared lock NOT held. Failed callbacks/claims remain
        # owned in the same quarantine used by direct construction rollback.
        with self.state.lock:
            children = list(entry.retiring)
        complete = True
        for child in children:
            released = release_device(child, rollback=True, logger=self.logger)
            with self.state.lock:
                if released:
                    if self.state.quarantined.get(child.epoch) is child:
                        del self.state.quarantined[child.epoch]
                    self.state.release_claim(child.epoch)
                    entry.retiring.remove(child)
                else:
                    self.state.quarantine(child.epoch, child)
                    complete = False
        return complete

    def _drain_receivers(self, entry):
        # Destination gate held. Acquire a source gate only after surrender;
        # any future reverse path must not acquire these gates in reverse order.
        complete = True
        for receiver in list(entry.receivers):
            with self.state.gate(receiver.identity.route.device_id):
                if not receiver.drain():
                    complete = False
                    continue
                receiver.release()
                entry.receivers.remove(receiver)
        return complete

    def _refresh(self, entry, receiver=None):
        self._check(entry)
        if receiver is not None:
            receiver.check(receiver.identity.serial)  # Fence stale queued surrender before any RF query.
        if not self._drain_receivers(entry):
            raise OSError(errno.EBUSY, 'Previous receiver cleanup remains quarantined')
        if not self._drain_children(entry):
            raise OSError(errno.EBUSY, 'Previous dock child cleanup remains quarantined')
        if entry.control is None:
            control = self._control_factory(entry.path, entry.identity, lambda parent: parent is entry.identity and self._parent_current(entry))
            with self.state.lock:
                entry.control = control
                if not self._parent_current(entry):
                    control.retire()
            self._check(entry)
        try:
            target = entry.control.discover()
        except DockDisconnectedError:
            with self.state.lock:
                self._retire_child(entry)
            if not self._drain_children(entry):
                raise OSError(errno.EBUSY, 'Disconnected child cleanup remains quarantined')
            return None
        except BaseException:
            with self.state.lock:
                if entry.child is not None:
                    entry.child.available = False
                    if entry.child.identity is not None:
                        self.settings.invalidate(entry.child.identity)
            raise
        with self.state.lock:
            self._check(entry)
            if receiver is not None:
                receiver.check(target.serial)
                if entry.child is not None:
                    raise OSError(errno.EBUSY, 'Destination already has a child registration')
            if entry.child is not None and entry.child.target == target and self._ready(entry, entry.child) is not None:
                return entry.child.identity
            # A successful fresh identity can make an unknown child ready again.
            if (entry.child is not None and entry.child.target == target and not entry.child.retired
                    and entry.child.identity is not None and self.collection.is_current(entry.child.identity)
                    and self.state.current(entry.child.epoch) and entry.child.epoch.published):
                entry.child.available = True
                return entry.child.identity
            self._retire_child(entry)
        if not self._drain_children(entry):
            raise OSError(errno.EBUSY, 'Replacement child cleanup remains quarantined')
        child = None
        try:
            with self.state.lock:
                self._check(entry)
                device_id = entry.identity.route.device_id + '/slot1'
                if device_id in self.state.epochs or device_id in self.collection:
                    raise OSError(errno.EBUSY, 'Logical dock route is already owned')
                epoch = self.state.observe(SimpleNamespace(sys_name=device_id, sys_path=entry.path))
                child = _Child(epoch, target)
                entry.child = child
                if receiver is None:
                    self.state.reserve_serial(epoch, target.serial, self.collection)
            if receiver is not None:
                # A second verified target before surrender protects the source
                # from a stale destination observation. Source cleanup cannot be
                # rolled back; failure never silently republishes/rewrites it.
                if entry.control.discover() != target:
                    raise OSError(errno.ESTALE, 'Dock target changed before receiver surrender')
                with self.state.lock:
                    self._check(entry)
                    epoch.check()
                    receiver.begin(target.serial)
                    self.changed(False, receiver.identity)
                    entry.receivers.append(receiver)
                with self.state.gate(receiver.identity.route.device_id):
                    if not receiver.drain():
                        raise OSError(errno.EBUSY, 'Receiver cleanup remains quarantined')
                self._check(entry)
                epoch.check()
                if entry.control.discover() != target:
                    raise OSError(errno.ESTALE, 'Dock target changed while receiver drained')
                with self.state.lock:
                    self._check(entry)
                    epoch.check()
                    receiver.transfer(epoch)
                    entry.receivers.remove(receiver)
            session = entry.control.bind(target, lambda bound: child.session is bound and self._ready(entry, child) is not None)
            child.session = session
            child._construction_resources.own(session.close)
            service = self._child_factory(session, lambda: self._ready(entry, child))
            child.service = service
            child._construction_resources.own(service.close)
            child._construction_resources.own(service._unpublish_dbus)
            # Factory work may have waited. Confirm the whole kernel tuple again
            # before publication; never retry/adopt a changed target in this job.
            self._check(entry)
            epoch.check()
            if entry.control.discover() != target:
                raise OSError(errno.ESTALE, 'Dock identity changed during child construction')
            self._check(entry)
            epoch.check()
            service._publish_dbus()
            with self.state.lock:
                self._check(entry)
                epoch.check()
                self.state.reserve_serial(epoch, target.serial, self.collection)
                route = DeviceRoute(device_id, entry.identity.route.device_id, entry.identity.serial, 1)
                self.collection.add(device_id, target.serial, service, route=route)
                child.identity = self.collection[device_id].identity
                epoch.published, child.available = True, True
                self.changed(True, child.identity)
            return child.identity
        except BaseException:
            if child is not None:
                with self.state.lock:
                    if entry.child is child:
                        self._retire_child(entry)
                self._drain_children(entry)
            if receiver is not None and receiver in entry.receivers and receiver.drained:
                receiver.release()
                entry.receivers.remove(receiver)
            raise

    def _capture_setting(self, identity):
        # Shared lock held; exact record ownership is distinct from availability.
        entry = self._parents.get(identity.route.physical_id)
        child = None if entry is None else entry.child
        if child is None or child.identity is not identity or self._owned(entry, child) is not identity:
            raise OSError(errno.ESTALE, 'Setting request belongs to a retired registration')
        return entry, child

    def _check_setting(self, entry, child, identity, intent=None):
        with self.state.lock:
            if self._capture_setting(identity) != (entry, child):
                raise OSError(errno.ESTALE, 'Setting request changed registration')
            if intent is not None and not self.settings.current(intent):
                raise OSError(errno.ESTALE, 'Setting request was superseded')
            if self._ready(entry, child) is None:
                raise OSError(errno.EAGAIN, 'Dock registration is currently unavailable')

    def setting_snapshot(self, identity, setting):
        with self.state.lock:
            self._capture_setting(identity)
            return self.settings.snapshot(identity, setting)

    def _fence_dpi(self, entry, child, setting):
        if self.dpi_announcements is not None and setting in (DockSetting.DPI, DockSetting.DPI_STAGES):
            self.dpi_announcements.fence(entry, child)

    def _queue_setting(self, entry, child, action):
        # Shared lock held. Bound threads as well as RF traffic. A rejected new
        # write still retains requested intent, but requires an explicit retry.
        if child.setting_jobs >= MAX_DOCK_SETTING_JOBS:
            return self._failed(OSError(errno.EBUSY, 'Dock setting request queue is full'))
        child.setting_jobs += 1
        child.jobs_drained.clear()
        admission = []

        def admitted(worker):
            admission.append(worker)
            child.setting_workers.add(worker)

        def released():
            child.setting_jobs -= 1
            if admission:
                child.setting_workers.discard(admission[0])
            if not child.setting_jobs:
                child.jobs_drained.set()
        return self._start_worker(entry, Future(), action, lambda: None, released, admitted=admitted)

    def read_setting(self, identity, setting):
        if not isinstance(setting, DockSetting):
            return self._failed(ValueError('Unknown dock setting'))
        if setting is DockSetting.LIGHTING:
            return self._failed(OSError(errno.EOPNOTSUPP, 'Lighting has no validated visual-state getter'))
        with self.state.lock:
            try:
                entry, child = self._capture_setting(identity)
            except OSError as error:
                return self._failed(error)
            return self._queue_setting(entry, child, lambda _entry: self._read_setting(entry, child, identity, setting))

    def write_setting(self, identity, setting, values):
        try:
            validate_values(setting, values)
            with self.state.lock:
                entry, child = self._capture_setting(identity)
                intent = self.settings.request(identity.serial, setting, values)
                return self._queue_setting(entry, child, lambda _entry: self._write_setting(entry, child, identity, intent))
        except (OSError, ValueError) as error:
            return self._failed(error)

    def restore_setting(self, identity, setting):
        try:
            with self.state.lock:
                entry, child = self._capture_setting(identity)
                intent = self.settings.requested(identity.serial, setting)
                if intent is None:
                    raise OSError(errno.ENODATA, 'No requested setting to restore')
                return self._queue_setting(entry, child, lambda _entry: self._write_setting(entry, child, identity, intent))
        except (OSError, ValueError) as error:
            return self._failed(error)

    def _setting_error(self, entry, child, identity, setting, error, writing=False):
        with self.state.lock:
            if self._owned(entry, child) is not identity:
                return
            self.settings.invalidate(identity)
            if self.dpi_announcements is not None and setting in (DockSetting.DPI, DockSetting.DPI_STAGES):
                child.dpi_rebase = True  # An uncertain operation cannot authorize an older cached report after recovery.
            if isinstance(error, DockDisconnectedError):
                self._retire_child(entry)
            else:
                child.available = False
                if writing:
                    self.settings.unconfirmed(identity, setting)
        if isinstance(error, DockDisconnectedError):
            self._drain_children(entry)  # Unpublish/drain only, never re-query.

    def _read_setting(self, entry, child, identity, setting):
        self._check_setting(entry, child, identity)
        try:
            values = child.session.read(setting)
        except OSError as error:
            self._setting_error(entry, child, identity, setting, error)
            raise
        self._fence_dpi(entry, child, setting)
        with self.state.lock:
            self._check_setting(entry, child, identity)
            self.settings.observe(identity, setting, values)
            return self.settings.snapshot(identity, setting)

    def _write_setting(self, entry, child, identity, intent):
        # Intent durability precedes physical I/O. Never persist an observed
        # success flag or kernel/daemon token, and never retry a failed write.
        self.settings.flush()
        self._check_setting(entry, child, identity, intent)
        try:
            child.session.write(intent.setting, intent.values)
        except OSError as error:
            self._setting_error(entry, child, identity, intent.setting, error, writing=True)
            raise
        self._fence_dpi(entry, child, intent.setting)
        with self.state.lock:
            try:
                self._check_setting(entry, child, identity, intent)
            except OSError:
                if self._owned(entry, child) is identity:
                    self.settings.unconfirmed(identity, intent.setting)
                raise
            self.settings.confirm(identity, intent)
            return self.settings.snapshot(identity, intent.setting)

    def detach(self, parent):
        """Fence immediately, then asynchronously unpublish/drain without I/O."""
        with self.state.lock:
            entry = self._parents.get(parent.route.device_id)
            if entry is None or entry.identity is not parent:
                future = Future()
                future.set_result(None)
                return future
            self._retire_parent(entry)
            if self._stopping:
                return self._failed(DiscoveryCancelled())
            if entry.cleanup is not None:
                return entry.cleanup
            before = None if entry.returning is None else entry.returning.finished.wait
            return self._spawn(entry, 'cleanup', self._cleanup, before=before)

    def _retire_parent(self, entry):
        entry.retired = True
        if entry.returning is not None:
            entry.returning.cancel()
        if entry.control is not None:
            entry.control.retire()
        self._retire_child(entry)

    def _cleanup(self, entry):
        if entry.returning is not None:
            raise OSError(errno.EBUSY, 'Reverse handover still owns dock cleanup')
        complete = self._drain_children(entry)
        if not self._drain_receivers(entry):
            complete = False
        if entry.control is not None:
            entry.control.close()
        if not complete:
            raise OSError(errno.EBUSY, 'Dock child resources remain quarantined')
        with self.state.lock:
            if self._parents.get(entry.identity.route.device_id) is entry:
                del self._parents[entry.identity.route.device_id]

    def begin_close(self):
        """I/O-free fence before a daemon snapshots or joins shared workers."""
        with self.state.lock:
            self._stopping = True
            for entry in self._parents.values():
                self._retire_parent(entry)

    def close(self):
        with self.state.lock:
            if threading.current_thread() in self._workers:
                raise RuntimeError('Dock shutdown must run outside its own workers/callbacks')
            self.begin_close()
            entries = list(self._parents.values())
            workers = list(self._workers)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join()
        complete = True
        for entry in entries:
            with self.state.gate(entry.identity.route.device_id + '/slot1'):
                try:
                    self._cleanup(entry)
                except Exception as error:
                    self.logger.warning('Could not drain dock resources: %s', error)
                    complete = False
        try:
            self.settings.flush()  # Requested intent only; no device access.
        except Exception as error:
            self.logger.warning('Could not flush pending dock intent: %s', error)
            complete = False
        return complete
