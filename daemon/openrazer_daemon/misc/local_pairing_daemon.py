# SPDX-License-Identifier: GPL-2.0-or-later

"""Pairing-only LocalDockProcess embedding, not settings or legacy startup.

The enclosing process must own org.razer first. One stable physical topology is
admitted; any USB/HID change stops this cohort. No automatic rescan or restoration
occurs. A new, independently requested cohort is needed after topology changes.
"""

from concurrent.futures import Future
import threading
from types import SimpleNamespace

import dbus
import dbus.service

from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, DiscoveryCancelled
from openrazer_daemon.misc.dock_pairing_registration import PairingDockRegistration
from openrazer_daemon.misc.dock_pairing_replies import PairingReplies
from openrazer_daemon.misc.dock_pairing_topology import PairingTopology
from openrazer_daemon.misc.dock_pairing_types import PairingError
from openrazer_daemon.misc.local_dock_config import read_configuration
from openrazer_daemon.misc.local_pairing_monitor import LocalPairingMonitor


class LocalPairingDaemon(DBusService):
    def __init__(self, options, publication, stopped, *, monitor_factory=LocalPairingMonitor):
        self.options, self.publication, self._request_stop = options, publication, stopped
        self._monitor_factory = monitor_factory
        self.state, self.collection = DeviceLifecycle(), DeviceCollection()
        self.registration = self.monitor = None
        self._entered = self._ready = self._stopping = self._closed = False
        self._cleanup_error = None
        self._close_lock = threading.Lock()
        self._root_entered = False
        self.failed = False
        self._defer_dbus_registration = True
        self._candidate_publication = publication
        self.replies = PairingReplies(self.state, self._current)

    def _current(self):
        with self.state.lock:
            return self._ready and not self._stopping

    def _checkpoint(self):
        with self.state.lock:
            if self._stopping:
                raise DiscoveryCancelled()

    def initialize(self):
        if self._entered:
            raise RuntimeError('Pairing-only initialization is one-shot')
        self._entered = True
        self._checkpoint()
        read_configuration(self.options.config_path)  # Validate disabled legacy policy; no persistence owner.
        self._checkpoint()
        self.monitor = self._monitor_factory(self._changed, self._monitor_failed)
        self.monitor.open()
        self._checkpoint()
        self.monitor.start()
        self._checkpoint()
        topology = PairingTopology(self.monitor.context)
        physical = topology.capture()
        with self.state.lock:
            self._checkpoint()
            epoch = self.state.observe(SimpleNamespace(sys_name=physical.device_id, sys_path=physical.paths[1]))
            self.registration = PairingDockRegistration(self.state, self.collection, epoch, topology, self.publication)
        self.registration.execute()
        self._checkpoint()
        self._root_entered = True  # Retain even partial native initialization.
        DBusService.__init__(self, '/org/razer')
        self._checkpoint()
        self._publish_dbus()
        with self.state.lock:
            self._checkpoint()
            self._ready = True

    def _changed(self, device):
        if getattr(device, 'subsystem', None) in ('usb', 'hid'):
            self.begin_close()
            self._request_stop()  # Never join the monitor or query during its callback.

    def _monitor_failed(self):
        self.failed = True
        self.begin_close()
        self._request_stop()

    def begin_close(self):
        with self.state.lock:
            self._stopping = self.state.stopping = True
            self._ready = False
            self.state.stop_event.set()
            self.replies.retire()
            if self.registration is not None:
                self.registration.retire()
            if self.monitor is not None:
                self.monitor.retire()

    def close(self):
        thread = threading.current_thread()
        with self.state.lock:
            if (thread in self.replies._threads
                    or (self.monitor is not None and thread is getattr(self.monitor, 'worker', None))
                    or (self.registration is not None and (thread in self.registration.operations._threads
                                                           or (self.registration.owner is not None and thread is self.registration.owner._worker)))):
                raise RuntimeError('Pairing root reply cannot drain its own export')
        self.begin_close()
        with self._close_lock:
            return self._finish_close()

    def _finish_close(self):
        if self._cleanup_error is not None:
            raise self._cleanup_error
        if self._closed:
            return
        try:
            if self.monitor is not None:
                self.monitor.close()
            if self.registration is not None:
                self.registration.close()
            self.replies.drain()
            if self._root_entered:
                self._unpublish_dbus()
            if self.state.claims or self.state.quarantined or len(self.collection):
                raise PairingError('Unavailable')
        except BaseException:
            self._cleanup_error = PairingError('Unavailable')
            raise self._cleanup_error from None
        self._closed = True

    @dbus.service.method('razer.devices', out_signature='as', async_callbacks=('reply', 'failure'))
    def getDevices(self, reply, failure):
        def cached():
            future = Future()
            with self.state.lock:
                future.set_result(self.collection.serials())
            return future
        self.replies.submit(cached, lambda value: value, reply, failure)
