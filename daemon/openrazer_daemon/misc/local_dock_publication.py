# SPDX-License-Identifier: GPL-2.0-or-later

"""One fresh process-owned native bus/name; exports retain exact cleanup owners."""

import os
import threading

import dbus
import dbus.mainloop.glib


class LocalDockPublication:
    def __init__(self, address, stopped):
        self.address, self.stopped = address, stopped
        self.bus = None
        self._match = None
        self._owned = self._retired = self._entered = self._closed = False
        self._exports = {}
        self._publishing = set()
        self._active = 0
        self._lock = threading.RLock()

    def acquire(self):
        if self._entered:
            raise RuntimeError('Local bus acquisition is one-shot')
        self._entered = True
        if os.environ.get('DBUS_SESSION_BUS_ADDRESS') != self.address:
            raise ValueError('Local bus address changed before acquisition')
        if dbus.Bus.TYPE_SESSION in dbus.Bus._shared_instances:
            raise RuntimeError('Local daemon requires a fresh standalone process session bus')
        dbus.mainloop.glib.threads_init()
        loop = dbus.mainloop.glib.DBusGMainLoop(set_as_default=False)
        self.bus = dbus.SessionBus(mainloop=loop)
        self.bus.set_exit_on_disconnect(False)  # Native loss must enter owned cleanup, never libdbus exit(1).
        result = self.bus.request_name('org.razer', dbus.bus.NAME_FLAG_DO_NOT_QUEUE)
        if result != dbus.bus.REQUEST_NAME_REPLY_PRIMARY_OWNER:
            raise RuntimeError('OpenRazer singleton is already owned')
        self._owned = True
        self._match = self.bus.add_signal_receiver(
            self._owner_changed, signal_name='NameOwnerChanged',
            dbus_interface='org.freedesktop.DBus', bus_name='org.freedesktop.DBus', arg0='org.razer')
        self.bus.call_on_disconnection(lambda _bus: self.stopped())

    def _owner_changed(self, _name, _old, new):
        if self.bus is not None and new != self.bus.get_unique_name():
            self.stopped()

    def retire(self):
        with self._lock:
            self._retired = True

    def check(self):
        if (not self._owned or self._closed or not self.bus.get_is_connected()
                or self.bus.get_name_owner('org.razer') != self.bus.get_unique_name()):
            raise RuntimeError('Local OpenRazer bus ownership was lost')

    def publish(self, service, path):
        with self._lock:
            if self._retired or self._closed or not self._owned:
                raise RuntimeError('Local publication is retired')
            old = self._exports.get(path)
            if path in self._publishing:
                raise RuntimeError('Local object publication is already in flight')
            if old is service and getattr(service, '_locations', None):
                return
            if old is not None and old is not service:
                raise RuntimeError('Local object path is already owned')
            self._exports[path] = service  # Retain even a partial/failed registration.
            self._publishing.add(path)
            self._active += 1
        try:
            self.check()
            service.add_to_connection(self.bus, path)
            with self._lock:
                if self._retired:
                    raise RuntimeError('Local publication retired during registration')
        finally:
            with self._lock:
                self._active -= 1
                self._publishing.discard(path)

    def unpublish(self, service):
        with self._lock:
            paths = [path for path, owner in self._exports.items() if owner is service]
            if not paths:
                return
            if any(path in self._publishing for path in paths):
                raise RuntimeError('Local object publication has not drained')
            self._active += 1
        try:
            if getattr(service, '_locations', None):
                service.remove_from_connection()
            with self._lock:
                for path in paths:
                    if self._exports.get(path) is service:
                        del self._exports[path]
        finally:
            with self._lock:
                self._active -= 1

    def close(self):
        self.retire()
        with self._lock:
            if self._active or self._exports:
                raise RuntimeError('Local exports have not drained')
            if self._closed:
                return
        if self._match is not None:
            self._match.remove()
            self._match = None
        if self.bus is not None:
            if self._owned and self.bus.get_is_connected():
                if self.bus.get_name_owner('org.razer') == self.bus.get_unique_name():
                    self.bus.release_name('org.razer')
            self.bus.close()
        self._closed = True
