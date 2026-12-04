# SPDX-License-Identifier: GPL-2.0-or-later

"""Bound native replies separately from pairing work; never wait for queued GLib.

Retirement discards queued callbacks without calling a potentially closed native
connection. Dispatch already entered on the native thread must drain before export
or pin release. Scheduling/delivery failures are sticky, not clean shutdown.
"""

from concurrent.futures import Future
from dataclasses import dataclass
import threading

import dbus

from openrazer_daemon.misc.dock_pairing_types import PairingError


def wire_error(error):
    code = error.code if isinstance(error, PairingError) else 'Unavailable'
    return dbus.DBusException('Dock pairing: ' + code, name='org.razer.Error.' + code)


@dataclass(eq=False)
class _Reply:
    reply: object
    failure: object
    dispatching: bool = False
    retired: bool = False


class PairingReplies:
    def __init__(self, state, current):
        self.state, self.current = state, current
        self._calls, self._threads = set(), {}
        self._retired = False
        self._error = None
        self._drained = threading.Event()
        self._drained.set()
        from gi.repository import GLib
        self.idle_add = GLib.idle_add

    def _release(self, call):
        call.reply = call.failure = None
        self._calls.discard(call)

    def retire(self):
        with self.state.lock:
            self._retired = True
            for call in list(self._calls):
                call.retired = True
                if not call.dispatching:
                    self._release(call)

    def drain(self):
        self.retire()
        with self.state.lock:
            if threading.current_thread() in self._threads:
                raise RuntimeError('Pairing reply cannot drain its own native export')
        self._drained.wait()
        if self._error is not None:
            raise self._error

    def _failed(self):
        with self.state.lock:
            self._error = self._error or PairingError('Unavailable')
        self.retire()

    def _emit(self, call, value, error):
        thread = threading.current_thread()
        with self.state.lock:
            if call.retired or self._retired:
                self._release(call)
                return False
            call.dispatching = True
            self._threads[thread] = self._threads.get(thread, 0) + 1
            self._drained.clear()
            native_reply, native_failure = call.reply, call.failure
            current = self.current()
        try:
            if not current:
                native_failure(wire_error(PairingError('StaleRegistration')))
            elif error is not None:
                native_failure(error)
            else:
                native_reply(value)
        except BaseException:
            self._failed()
        finally:
            with self.state.lock:
                call.dispatching = False
                self._threads[thread] -= 1
                if not self._threads[thread]:
                    del self._threads[thread]
                if not self._threads:
                    self._drained.set()
                self._release(call)
        return False

    def submit(self, action, encode, reply, failure):
        if not callable(reply) or not callable(failure):
            raise ValueError('Pairing requires both native reply callbacks')
        rejected = None
        with self.state.lock:
            if self._retired or not self.current():
                rejected = PairingError('StaleRegistration')
            elif len(self._calls) >= 16:
                rejected = PairingError('Busy')
            else:
                call = _Reply(reply, failure)
                self._calls.add(call)
        if rejected is not None:
            self._emit(_Reply(reply, failure), None, wire_error(rejected))
            return
        try:
            future = action()
        except BaseException as error:
            future = Future()
            future.set_exception(error)

        def completed(done):
            try:
                value, error = encode(done.result()), None
            except BaseException as caught:
                value, error = None, wire_error(caught)

            with self.state.lock:
                if call.retired or self._retired:
                    self._release(call)
                    return
            try:
                self.idle_add(lambda: self._emit(call, value, error))
            except BaseException:
                self._failed()
        future.add_done_callback(completed)
