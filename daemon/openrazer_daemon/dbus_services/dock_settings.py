# SPDX-License-Identifier: GPL-2.0-or-later

"""Opt-in generation-bound settings, independent from legacy physical APIs."""

from concurrent.futures import Future
from dataclasses import dataclass
import errno
import threading

import dbus
import dbus.service

from openrazer_daemon.dbus_services.dock import DockNagaService
from openrazer_daemon.misc.dock_cohort import DockIntentStorageError
from openrazer_daemon.misc.dock_transport import DockSetting, validate_values


INTERFACE = 'razer.device.dock.settings'


def _error(error):
    if isinstance(error, dbus.DBusException):
        return error
    if isinstance(error, DockIntentStorageError):
        name = 'PersistenceUnavailable'
    elif isinstance(error, ValueError):
        name = 'InvalidArgument'
    else:
        name = {errno.ESTALE: 'StaleRegistration', errno.EBUSY: 'Busy', errno.EOPNOTSUPP: 'NotSupported',
                errno.EAGAIN: 'NotReady', errno.ENODATA: 'NotReady', errno.ECANCELED: 'NotReady', errno.ENOTCONN: 'NotReady'}.get(getattr(error, 'errno', None), 'Unavailable')
    return dbus.DBusException(str(error), name='org.razer.Error.' + name)


def snapshot_dbus(identity, setting, snapshot):
    return dbus.Dictionary({
        'schema_version': dbus.UInt32(1), 'serial': dbus.String(identity.serial), 'generation': dbus.UInt64(identity.generation),
        'setting': dbus.String(setting.value), 'has_requested': dbus.Boolean(snapshot.requested is not None),
        'requested': dbus.Array(snapshot.requested or (), signature='q'), 'revision': dbus.UInt64(snapshot.revision or 0),
        'has_observed': dbus.Boolean(snapshot.observed is not None), 'observed': dbus.Array(snapshot.observed or (), signature='q'),
        'observation_status': dbus.String(snapshot.observation_status), 'pending': dbus.Boolean(snapshot.pending),
        'requested_persisted': dbus.Boolean(snapshot.requested_persisted),
    }, signature='sv')


@dataclass(eq=False)
class _Call:
    cancelled: bool = False
    dispatching: bool = False
    released: bool = False


class _Replies:
    """Bound replies separately from backend jobs; no GLib wait on a route gate.

    Backend jobs retain their own lifecycle ownership through completion. Queued
    stale jobs reject before session I/O; queued replies need no service resource.
    Only an already-dispatching native completion must drain before unpublication.
    """

    def __init__(self, service, state, current):
        self.service, self.state, self.current = service, state, current
        self.calls, self.threads = {}, {}
        self.retired = False
        self.drained = threading.Event()
        self.drained.set()
        from gi.repository import GLib
        self.idle_add = GLib.idle_add

    def _release(self, call):
        if not call.released:
            call.released = True
            self.calls.pop(call, None)

    def retire(self):
        with self.state.lock:
            self.retired = True
            for call in list(self.calls):
                call.cancelled = True
                if not call.dispatching:
                    self._release(call)

    def drain(self):
        self.retire()
        with self.state.lock:
            if threading.current_thread() in self.threads:
                raise RuntimeError('Settings completion cannot unpublish itself')
        self.drained.wait()

    def submit(self, action, encode, reply, failure):
        rejected = None
        with self.state.lock:
            if self.retired or not self.current():
                rejected = OSError(errno.ESTALE, 'Settings registration retired')
            elif len(self.calls) >= 16:
                rejected = OSError(errno.EBUSY, 'Settings reply admission is full')
            else:
                call = _Call()
                self.calls[call] = True
        if rejected is not None:
            failure(_error(rejected))
            return
        try:
            future = action()
        except Exception as error:
            future = Future()
            future.set_exception(error)

        def completed(result):
            try:
                value, error = result.result(), None
            except Exception as caught:
                value, error = None, caught

            def emit():
                thread = threading.current_thread()
                with self.state.lock:
                    admitted = not call.cancelled and not self.retired and self.current()
                    if admitted:
                        call.dispatching = True
                        self.threads[thread] = self.threads.get(thread, 0) + 1
                        self.drained.clear()
                try:
                    if not admitted:
                        failure(_error(OSError(errno.ESTALE, 'Settings reply belongs to a retired registration')))
                    elif error is not None:
                        failure(_error(error))
                    else:
                        try:
                            payload = encode(value)
                        except Exception as encoding_error:
                            failure(_error(encoding_error))
                        else:
                            reply(payload)
                finally:
                    with self.state.lock:
                        if admitted:
                            self.threads[thread] -= 1
                            if not self.threads[thread]:
                                del self.threads[thread]
                            call.dispatching = False
                            if not self.threads:
                                self.drained.set()
                        self._release(call)
                return False
            try:
                self.idle_add(emit)
            except Exception as dispatch_error:
                with self.state.lock:
                    self._release(call)
                self.service.logger.warning('Could not schedule settings reply: %s', dispatch_error)
        future.add_done_callback(completed)


class DockNagaSettingsService(DockNagaService):
    def __init__(self, session, ready, driver_version, lifecycle):
        self.lifecycle = lifecycle
        self.logger = lifecycle.logger
        self._replies = _Replies(self, lifecycle.state, self._current)
        super().__init__(session, ready, driver_version)

    def _current(self):
        if self._closed or self._registration is None:
            return False
        try:
            _, child = self.lifecycle._capture_setting(self._registration)
            return child.service is self
        except OSError:
            return False

    def _arguments(self, generation, name):
        if (type(generation) not in (int, dbus.UInt64) or not 1 <= generation < (1 << 64)
                or type(name) not in (str, dbus.String) or not 1 <= len(name) <= 64):
            raise ValueError('Invalid settings generation or name')
        setting = DockSetting(str(name))
        with self.lifecycle.state.lock:
            if not self._current() or int(generation) != self._registration.generation:
                raise OSError(errno.ESTALE, 'Expected settings registration changed')
            return self._registration, setting

    def _request(self, generation, name, action, reply, failure):
        try:
            identity, setting = self._arguments(generation, name)
        except (ValueError, OSError) as error:
            failure(_error(error))
            return
        self._replies.submit(lambda: action(identity, setting), lambda value: snapshot_dbus(identity, setting, value), reply, failure)

    def retire_settings(self):
        self._replies.retire()

    def _unpublish_dbus(self):
        self._replies.drain()
        super()._unpublish_dbus()

    def close(self):
        self.retire_settings()
        super().close()

    @dbus.service.method(INTERFACE, in_signature='ts', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def readSetting(self, generation, name, reply, failure):
        self._request(generation, name, self.lifecycle.read_setting, reply, failure)

    @dbus.service.method(INTERFACE, in_signature='tsaq', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def writeSetting(self, generation, name, values, reply, failure):
        try:
            if (type(values) not in (tuple, list, dbus.Array) or not 1 <= len(values) <= 16
                    or any(type(value) not in (int, dbus.UInt16) for value in values)
                    or type(name) not in (str, dbus.String) or not 1 <= len(name) <= 64):
                raise ValueError('Settings values must be unsigned 16-bit integers')
            values = tuple(int(value) for value in values)
            validate_values(DockSetting(str(name)), values)
        except (TypeError, ValueError) as error:
            failure(_error(ValueError(str(error))))
            return
        self._request(generation, name, lambda identity, setting: self.lifecycle.write_setting(identity, setting, values), reply, failure)

    @dbus.service.method(INTERFACE, in_signature='ts', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def restoreSetting(self, generation, name, reply, failure):
        self._request(generation, name, self.lifecycle.restore_setting, reply, failure)

    @dbus.service.method(INTERFACE, in_signature='ts', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def getSettingState(self, generation, name, reply, failure):
        def state(identity, setting):
            future = Future()
            future.set_result(self.lifecycle.setting_snapshot(identity, setting))
            return future
        self._request(generation, name, state, reply, failure)

    @dbus.service.method('razer.device.misc', out_signature='ai')
    def getSupportedPollRates(self):
        self._identity()
        return [125, 500, 1000, 2000, 4000, 8000]
