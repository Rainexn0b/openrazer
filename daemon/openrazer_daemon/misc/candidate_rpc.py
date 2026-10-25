# SPDX-License-Identifier: GPL-2.0-or-later

"""Bounded candidate dispatch; retirement never waits for queued GLib replies.

The owner supplies I/O-free admission predicates and an operation context that
retains its resources for the whole call. Drain includes accepted-but-not-started
jobs and already-dispatching completions, not only the endpoint's operation.
This helper does not enroll owners or alter the physical device registry.
"""

from dataclasses import dataclass, field
from functools import wraps
import inspect
import threading

import dbus
import dbus.service


@dataclass(eq=False)
class _Reply:
    delivered: threading.Event = field(default_factory=threading.Event)
    dispatching: bool = False
    cancelled: bool = False


def add_async_method(service, interface_name, function_name, function, in_signature, out_signature, byte_arrays, *, operation, dispatch):
    """Keep external D-Bus and internal Python signatures on candidate subclasses."""
    callback = getattr(function, '__func__', function)

    @wraps(callback)
    def call(self, *args, reply=None, failure=None, **kwargs):
        if reply is not None or failure is not None:
            if not callable(reply) or not callable(failure):
                raise ValueError('Both D-Bus completion callbacks are required')
            getattr(self, dispatch)(callback, args, kwargs, reply, failure, out_signature)
            return None
        with getattr(self, operation)():
            return callback(self, *args, **kwargs)
    # Base copy_func copies code only, dropping signature metadata. Install
    # directly, retaining the legacy signature used by restore/effect helpers.
    call.__name__ = function_name
    signature = inspect.signature(callback)
    call.__signature__ = signature.replace(parameters=[*signature.parameters.values(),
                                                       inspect.Parameter('reply', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None),
                                                       inspect.Parameter('failure', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None)])
    method = dbus.service.method(interface_name, in_signature=in_signature, out_signature=out_signature,
                                 byte_arrays=byte_arrays, async_callbacks=('reply', 'failure'))(call)
    method.__signature__ = signature
    key = next(key for key in service._dbus_class_table if key.endswith('.' + service.__class__.__name__))
    service._dbus_class_table[key].setdefault(interface_name, {})[function_name] = method
    setattr(service.__class__, function_name, method)


class CandidateRPC:
    def __init__(self, service, state, operation, ready, current, *, label, worker_name):
        self.service, self.state = service, state
        self.operation, self.ready, self.current = operation, ready, current
        self.label, self.worker_name = label, worker_name
        self.replies = {}
        self.jobs = 0
        self.drained = threading.Event()
        self.drained.set()
        from gi.repository import GLib
        self.idle_add = GLib.idle_add

    def cancel_replies(self):
        with self.state.lock:
            for completion in self.replies.values():
                completion.cancelled = True
                if not completion.dispatching:
                    completion.delivered.set()

    def dispatch(self, callback, args, kwargs, reply, failure, out_signature):
        token, completion = object(), _Reply()
        delivered = completion.delivered

        def schedule(value, error):
            def emit():
                try:
                    with self.state.lock:
                        completion.dispatching = True
                        current = not completion.cancelled and self.ready() and self.current()
                    if not current:
                        failure(dbus.DBusException(self.label + ' registration retired', name='org.razer.Error.NotReady'))
                    elif error is not None:
                        failure(error)
                    elif not out_signature:
                        reply()
                    elif len(tuple(dbus.Signature(out_signature))) == 1:
                        reply(value)
                    else:
                        reply(*value)
                finally:
                    with self.state.lock:
                        completion.dispatching = False
                        delivered.set()
                return False
            self.idle_add(emit)

        def run():
            scheduled = False
            try:
                with self.operation():
                    value = callback(self.service, *args, **kwargs)
                    schedule(value, None)
                    scheduled = True
                    delivered.wait()
            except BaseException as error:
                if not scheduled:
                    try:
                        schedule(None, error)
                        delivered.wait()
                    except Exception as dispatch_error:
                        self.service.logger.warning('Could not complete %s D-Bus call: %s', self.label.lower(), dispatch_error)
            finally:
                with self.state.lock:
                    self.replies.pop(token, None)
                    self.jobs -= 1
                    self.state.workers.discard(threading.current_thread())
                    if not self.jobs:
                        self.drained.set()

        with self.state.lock:
            if not self.ready():
                raise dbus.DBusException(self.label + ' is not ready', name='org.razer.Error.NotReady')
            if self.jobs >= 16:
                raise dbus.DBusException(self.label + ' request queue is full', name='org.razer.Error.Busy')
            self.jobs += 1
            self.drained.clear()
            self.replies[token] = completion
            worker = None
            try:
                worker = threading.Thread(target=run, name=self.worker_name, daemon=True)
                self.state.workers.add(worker)
                worker.start()
            except BaseException:
                self.replies.pop(token, None)
                self.jobs -= 1
                if worker is not None:
                    self.state.workers.discard(worker)
                if not self.jobs:
                    self.drained.set()
                raise
