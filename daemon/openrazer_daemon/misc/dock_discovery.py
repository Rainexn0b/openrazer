# SPDX-License-Identifier: GPL-2.0-or-later

"""Private opt-in dock discovery. No automatic handover, pairing or restore.

Requests/retirement are bookkeeping-only. Workers own parent construction and
query-free cleanup. One passive watcher and one coalesced verification request
are allowed per parent; timeouts never query RF. Child and physical route gates
are never held while waiting for each other's workers.
"""

from concurrent.futures import Future
from dataclasses import dataclass, field
import errno
import logging
import os
import threading

from openrazer_daemon.dbus_services.dock import DockNagaService
from openrazer_daemon.misc.device_lifecycle import ConstructionResources, DiscoveryCancelled, DiscoveryGeneration
from openrazer_daemon.misc.dock_candidate import CandidateDockRegistration
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_notifications import DockNotifications


MAX_DOCK_PARENTS = 16


@dataclass(eq=False)
class _Entry:
    registration: CandidateDockRegistration
    identity: object = None
    active: object = None
    cleanup: object = None
    child_cleanup: object = None
    verifying: object = None
    dirty: bool = False
    retired: bool = False
    watcher: object = None
    dpi_watcher: object = None
    registration_worker: object = None
    version: str = ''
    resources: ConstructionResources = field(default_factory=ConstructionResources)

    @property
    def epoch(self):
        return self.registration.epoch


class DockDiscovery:
    def __init__(self, state, collection, *, logger=None, changed=None, watcher_factory=DockNotifications, settings_cohort=None):
        self.state, self.collection = state, collection
        self.logger = logger or logging.getLogger('razer.dock')
        self._changed = changed
        self._watcher_factory = watcher_factory
        self._entries, self._workers = {}, set()
        self._verifications = set()
        self._stopping = False
        self.settings_cohort = settings_cohort
        self.children = DockLifecycle(state, collection, self._child, control_factory=self._control,
                                      logger=self.logger, changed=self._change,
                                      settings=None if settings_cohort is None else settings_cohort.store,
                                      dpi_announcements=settings_cohort is not None)

    def _change(self, added, identity):
        if self._changed is not None:
            self._changed(added, identity)
        if added and self.settings_cohort is not None and identity.route.parent_serial is not None:
            entry = next((entry for entry in self._entries.values()
                          if entry.identity is not None and entry.identity.route.device_id == identity.route.physical_id), None)
            if entry is not None:
                self._notify_dpi(entry)  # Bookkeeping-only admission after publication/handover.

    def _child(self, session, ready):
        with self.state.lock:
            entry = next((entry for entry in self._entries.values() if entry.identity is session.control.parent), None)
            if entry is None or entry.retired:
                raise DiscoveryCancelled()
            version = entry.version
        if self.settings_cohort is not None:
            if not self.settings_cohort.loaded:
                raise DiscoveryCancelled()
            from openrazer_daemon.dbus_services.dock_settings import DockNagaSettingsService
            return DockNagaSettingsService(session, ready, version, self.children)
        return DockNagaService(session, ready, version)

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
            return epoch in self._entries or self.children.owns(epoch)

    def epoch_for_route(self, route):
        with self.state.lock:
            return next((epoch for epoch in self._entries if epoch.device_id == route), None)

    def _current(self, entry):
        return (not self._stopping and not entry.retired and self._entries.get(entry.epoch) is entry
                and entry.registration._current())

    def _control(self, path, parent, current):
        with self.state.lock:
            entry = next((entry for entry in self._entries.values() if entry.identity is parent), None)
            if entry is None or not self._current(entry) or entry.epoch.sys_path != path:
                raise DiscoveryCancelled()
            service = entry.registration.service
        return service.create_dock_control(parent, current)

    def register(self, epoch, **kwargs):
        with self.state.lock:
            if (not isinstance(epoch, DiscoveryGeneration) or self._stopping or not self.state.current(epoch)
                    or kwargs.get('device_path') != epoch.sys_path):
                return self._result(error=DiscoveryCancelled())
            entry = self._entries.get(epoch)
            if entry is not None:
                if entry.retired:
                    return self._result(error=DiscoveryCancelled())
                if entry.active is not None:
                    return entry.active
                return self._result(entry.identity) if self._current(entry) else self._result(error=DiscoveryCancelled())
            if (len(self._entries) >= MAX_DOCK_PARENTS or len(self._workers) >= MAX_DOCK_PARENTS
                    or epoch in self.state.discovery_workers or epoch in self.state.quarantined
                    or epoch.device_id in self.collection or epoch.device_id in self.state.pending_retries
                    or any(old.epoch.device_id == epoch.device_id for old in self._entries.values())):
                return self._result(error=OSError(errno.EBUSY, 'Dock route or discovery admission is already owned'))
            entry = _Entry(CandidateDockRegistration(self.state, self.collection, epoch))
            self._entries[epoch] = entry
            return self._spawn(entry, 'active', lambda: self._register(entry, kwargs), discovery=True)

    def _spawn(self, entry, attribute, action, *, discovery=False, verification=False):
        future = Future()
        setattr(entry, attribute, future)

        def finished():
            if getattr(entry, attribute) is future:
                setattr(entry, attribute, None)

        def run():
            result, error = None, None
            try:
                if future.set_running_or_notify_cancel():
                    result = action()
                elif not verification:
                    with self.state.lock:
                        self._retire(entry)
                    self._cleanup(entry)
            except BaseException as caught:
                error = caught
            finally:
                with self.state.lock:
                    if not verification:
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
                        self._verifications.discard(threading.current_thread())
                        self.state.workers.discard(threading.current_thread())
                        if verification:
                            finished()  # Admission includes every Future callback.
                            if entry.dirty and self._current(entry):
                                self._verify(entry)
        worker = None
        try:
            worker = threading.Thread(target=run, name='razer-dock-discovery', daemon=True)
            self._workers.add(worker)
            if verification:
                self._verifications.add(worker)
            self.state.workers.add(worker)
            if discovery:
                entry.registration_worker = worker
                self.state.discovery_workers[entry.epoch] = worker
            worker.start()
        except BaseException as error:
            finished()
            self._workers.discard(worker)
            self._verifications.discard(worker)
            self.state.workers.discard(worker)
            if self.state.discovery_workers.get(entry.epoch) is worker:
                self.state.discovery_workers.pop(entry.epoch, None)
            if discovery:
                self._entries.pop(entry.epoch, None)
            future.set_exception(error)
        return future

    def _register(self, entry, kwargs):
        executed = False
        try:
            if self.settings_cohort is not None:
                self.settings_cohort.start().result()  # Load outside either route gate and before device I/O.
            with self.state.gate(entry.epoch.device_id):
                entry.registration.execute(**kwargs)
                executed = True
            entry.version = entry.registration.service.getDriverVersion()
            descriptor = entry.registration.service.open_dock_notification()
            try:
                watcher = self._watcher_factory(descriptor, lambda: self.notify(entry.epoch))
            except BaseException:
                os.close(descriptor)
                raise
            entry.resources.own(watcher.close)
            if self.settings_cohort is not None:
                try:
                    dpi_descriptor = entry.registration.service.open_dock_notification('mouse_dpi_observation')
                except FileNotFoundError:
                    pass  # Older candidate: no passive DPI support, never use the unversioned file.
                else:
                    try:
                        entry.dpi_watcher = DockNotifications(dpi_descriptor, lambda: self._notify_dpi(entry))
                    except BaseException:
                        os.close(dpi_descriptor)
                        raise
                    entry.resources.own(entry.dpi_watcher.close)
            with self.state.lock:
                entry.watcher = watcher
                if entry.retired or self._stopping or not entry.registration._current():
                    watcher.request_stop()
                    raise DiscoveryCancelled()
                entry.identity = entry.registration.identity
                watcher.thread = threading.Thread(target=lambda: self._watch(entry), name='razer-dock-notifications', daemon=True)
                self.state.workers.add(watcher.thread)
                try:
                    watcher.thread.start()
                except BaseException:
                    self.state.workers.discard(watcher.thread)
                    raise
                if entry.dpi_watcher is not None:
                    dpi_watcher = entry.dpi_watcher
                    dpi_watcher.thread = threading.Thread(target=lambda: self._watch_dpi(entry), name='razer-dock-dpi-notifications', daemon=True)
                    self.state.workers.add(dpi_watcher.thread)
                    try:
                        dpi_watcher.thread.start()
                    except BaseException:
                        self.state.workers.discard(dpi_watcher.thread)
                        raise
                self._change(True, entry.identity)
                return entry.identity
        except BaseException:
            with self.state.lock:
                self._retire(entry)
            if executed:
                self._cleanup(entry)
            else:
                # execute already rolled back. Never silently retry a failed
                # constructor/resource release in the same registration request.
                with self.state.lock:
                    if entry.epoch not in self.state.quarantined and entry.registration._raw is None:
                        self._entries.pop(entry.epoch, None)
            raise

    def _watch(self, entry):
        try:
            entry.watcher.run()
        except Exception as error:
            self.logger.warning('Dock passive watcher stopped: %s', error)
            self.notify(entry.epoch)  # Verify once; never infer confirmed down.
        finally:
            with self.state.lock:
                self.state.workers.discard(threading.current_thread())

    def notify(self, epoch):
        """One active verification plus a dirty bit, including duplicate up events."""
        with self.state.lock:
            entry = self._entries.get(epoch)
            if entry is None or not self._current(entry) or entry.identity is None:
                return None
            if entry.verifying is not None:
                entry.dirty = True
                return entry.verifying
            return self._verify(entry)

    def _notify_dpi(self, entry):
        with self.state.lock:
            if not self._current(entry) or entry.identity is None:
                return None
            return self.children.dpi_announcements.notify(entry.identity)

    def _watch_dpi(self, entry):
        try:
            entry.dpi_watcher.run()
        except Exception as error:
            self.logger.debug('Dock passive DPI watcher stopped: %s', error)
        finally:
            with self.state.lock:
                self.state.workers.discard(threading.current_thread())

    def _verify(self, entry):
        entry.dirty = False
        if len(self._verifications) >= MAX_DOCK_PARENTS:
            return self._result(error=OSError(errno.EBUSY, 'Dock verification admission is full'))
        future = self._spawn(entry, 'verifying', lambda: self.children.refresh(entry.identity, entry.epoch.sys_path).result(), verification=True)

        def done(completed):
            try:
                if completed.result() is not None and self.settings_cohort is not None:
                    self._notify_dpi(entry)  # Recovery can consume cached DPI without a second RF request.
            except Exception as error:
                self.logger.debug('Dock verification unavailable: %s', error)
        future.add_done_callback(done)
        return future

    def _retire(self, entry):
        entry.retired, entry.dirty = True, False
        if entry.watcher is not None:
            entry.watcher.request_stop()
        if entry.dpi_watcher is not None:
            entry.dpi_watcher.request_stop()
        identity = entry.identity or entry.registration.identity
        if identity is not None and not self._stopping:
            entry.child_cleanup = self.children.detach(identity)
        if identity is not None and self.collection.is_current(identity):
            self._change(False, identity)
        entry.registration.retire()

    def detach(self, epoch):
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
        worker = entry.registration_worker
        if worker is not None and worker is not threading.current_thread() and worker.ident is not None:
            worker.join()  # Setup may still acquire a watcher FD after retirement.
        if not entry.resources.close(self.logger):
            raise OSError(errno.EBUSY, 'Dock watcher resources remain owned')
        if entry.child_cleanup is not None:
            try:
                entry.child_cleanup.result()  # No parent or child route gate is held.
            except Exception:
                pass  # The exact child-owner barrier below also covers a later shutdown retry.
        with self.state.lock:
            child_parent = self.children._parents.get(entry.epoch.device_id)
            if child_parent is not None and child_parent.identity is entry.registration.identity:
                raise OSError(errno.EBUSY, 'Dock child ownership has not drained')
        with self.state.gate(entry.epoch.device_id):
            if not entry.registration.drain():
                raise OSError(errno.EBUSY, 'Physical dock cleanup remains owned')
        with self.state.lock:
            if self._entries.get(entry.epoch) is entry:
                del self._entries[entry.epoch]

    def begin_close(self):
        with self.state.lock:
            self._stopping = True
            if self.settings_cohort is not None:
                self.settings_cohort.retire()
            self.children.begin_close()
            for entry in self._entries.values():
                self._retire(entry)

    def close(self):
        with self.state.lock:
            if (threading.current_thread() in self._workers or threading.current_thread() in self.children._workers
                    or (self.settings_cohort is not None and self.settings_cohort._worker is threading.current_thread())
                    or any(entry.dpi_watcher is not None and entry.dpi_watcher.thread is threading.current_thread() for entry in self._entries.values())
                    or any(entry.watcher is not None and entry.watcher.thread is threading.current_thread() for entry in self._entries.values())):
                raise RuntimeError('Dock discovery cannot drain its own worker/callback')
            self.begin_close()
            workers = list(self._workers)
        complete = self.children.close()
        for worker in workers:
            worker.join()
        with self.state.lock:
            entries = list(self._entries.values())
        for entry in entries:
            try:
                self._cleanup(entry)
            except Exception as error:
                self.logger.warning('Could not drain managed dock: %s', error)
                complete = False
        if self.settings_cohort is not None:
            try:
                self.settings_cohort.close()
            except Exception as error:
                self.logger.warning('Could not release candidate intent file: %s', error)
                complete = False
        return complete
