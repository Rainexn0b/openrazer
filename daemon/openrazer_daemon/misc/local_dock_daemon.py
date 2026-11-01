# SPDX-License-Identifier: GPL-2.0-or-later

"""Settings-only local embedding; never use eager legacy startup or quit.

Allocation is I/O-free. The external process owner acquires the singleton first,
then enters initialize on its owned worker, retaining this object on every failure.
Only the existing managed Dock Pro/Naga child paths are selected. No direct
receiver, effects/screensaver/autosave worker, mode policy or remapping is added.
"""

import configparser
import logging
import re
import threading

import dbus
import dbus.service
from gi.repository import GLib

from openrazer_daemon.daemon import RazerDaemon, __version__
from openrazer_daemon.dbus_services.dock_settings import DockNagaSettingsService
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.hardware.accessory import RazerMouseDockPro
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle, DiscoveryCancelled
from openrazer_daemon.misc.dock_cohort import DockSettingsCohort
from openrazer_daemon.misc.dock_discovery import DockDiscovery
from openrazer_daemon.misc.local_dock_config import read_configuration
from openrazer_daemon.misc.local_dock_monitor import LocalDockMonitor


class _Discovery(DockDiscovery):
    def _child(self, session, ready):
        service = super()._child(session, ready)
        if not isinstance(service, DockNagaSettingsService):
            raise RuntimeError('Local dock child must use the explicit settings cohort')
        service._candidate_publication = self.state.candidate_publication
        return service


class LocalDockDaemon(RazerDaemon):
    def __init__(self, options, publication, stopped):
        # Do not invoke RazerDaemon.__init__: all owned fields exist before I/O.
        self.options, self._candidate_publication, self._request_stop = options, publication, stopped
        self.logger = logging.getLogger('razer.local')
        self._config_file, self._persistence_file = options.config_path, None
        self._config, self._persistence = configparser.ConfigParser(), configparser.ConfigParser()
        self._unknown_serial_counter = {}
        self._test_dir = None
        self._device_classes = [RazerMouseDockPro]
        self._razer_devices = DeviceCollection()
        self._lifecycle = DeviceLifecycle()
        self._lifecycle.candidate_publication = publication
        self._device_lock = self._lifecycle.lock
        self._pending_device_retries = self._lifecycle.pending_retries
        self._persistence_lock = threading.RLock()
        self._stopping = self._ready = False
        self._candidate_receiver_lifecycle = None
        self._candidate_receiver_announced, self._candidate_dock_announced = {}, {}
        self._candidate_changes, self._candidate_change_queued = {}, False
        self._udev_collection_lock = threading.Lock()
        self._collecting_udev, self._collecting_udev_devices = False, []
        self._udev_observer = None
        self._defer_dbus_registration = True
        self._initialized = self._closed = False
        self.failed = False
        self._cohort = DockSettingsCohort(self._lifecycle, options.intent_path, forbidden_paths=(options.config_path,))
        self._candidate_dock_discovery = None

    def _checkpoint(self):
        with self._device_lock:
            if self._stopping:
                raise DiscoveryCancelled()

    def initialize(self):
        self._checkpoint()
        self._config = read_configuration(self.options.config_path)
        self._cohort.start().result()  # Before inventory, construction or device I/O.
        with self._device_lock:
            self._checkpoint()
            self._candidate_dock_discovery = _Discovery(
                self._lifecycle, self._razer_devices, logger=self.logger,
                changed=self._candidate_devices_changed, settings_cohort=self._cohort)
        DBusService.__init__(self, '/org/razer')
        self._initialized = True
        self._checkpoint()
        self._init_udev_monitor()
        self._checkpoint()
        self._udev_observer.start()
        self._load_devices(first_run=True)
        self._checkpoint()
        self._publish_dbus()
        with self._device_lock:
            self._checkpoint()
            self._ready = True

    def _udev_input_event(self, device):
        if re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}', device.sys_name, re.ASCII):
            super()._udev_input_event(device)

    def _monitor_failed(self):
        self.failed = True
        self._request_stop()

    def _init_udev_monitor(self):
        self._udev_observer = LocalDockMonitor(self._udev_input_event, self._monitor_failed)
        self._udev_observer.open()
        self._udev_context = self._udev_observer.context

    def _candidate_devices_changed(self, added, identity):
        with self._device_lock:
            if not self._ready:
                return  # Initial GetDevices describes startup; never premature signals.
        super()._candidate_devices_changed(added, identity)

    def begin_close(self):
        with self._device_lock:
            self._ready = False
            self._stopping = self._lifecycle.stopping = True
            self._lifecycle.stop_event.set()
            for epoch in self._lifecycle.epochs.values():
                epoch.cancelled.set()
            if self._candidate_dock_discovery is not None:
                self._candidate_dock_discovery.begin_close()
            else:
                self._cohort.retire()  # No manager/requests exist before successful load.

    def close(self):
        if self._closed:
            return
        self.begin_close()
        failures = []
        observer = self._udev_observer
        if observer is not None:
            try:
                observer.close()
                self._udev_context = None
            except BaseException as error:
                failures.append(error)
        try:
            if self._candidate_dock_discovery is None:
                self._cohort.close()
            elif not self._candidate_dock_discovery.close():
                raise RuntimeError('Local dock manager cleanup failed')
        except BaseException as error:
            failures.append(error)
        with self._device_lock:
            workers = list(self._lifecycle.workers)
            inflight = list(self._lifecycle.inflight.values())
        for worker in workers:
            try:
                worker.join()
            except BaseException as error:
                failures.append(error)
        for _thread, done in inflight:
            done.wait()
        with self._device_lock:
            if (self._lifecycle.workers or self._lifecycle.inflight or self._lifecycle.claims
                    or self._lifecycle.quarantined or len(self._razer_devices)):
                failures.append(RuntimeError('Local resource ownership has not drained'))
        if failures:
            raise RuntimeError('Local dock cleanup remains quarantined') from None
        if self._initialized or getattr(self, '_locations', None):
            self._unpublish_dbus()
        self._closed = True

    def _root_ready(self):
        with self._device_lock:
            if not self._ready or self._stopping:
                raise dbus.DBusException('Local daemon is not ready', name='org.razer.Error.NotReady')

    @dbus.service.method('razer.devices', out_signature='as')
    def getDevices(self):
        self._root_ready()
        with self._device_lock:
            return self._razer_devices.serials()

    @dbus.service.method('razer.devices', out_signature='s')
    def supportedDevices(self):
        self._root_ready()
        return self.supported_devices()

    @dbus.service.method('razer.daemon', out_signature='s')
    def version(self):
        self._root_ready()
        return __version__

    @dbus.service.method('razer.daemon')
    def stop(self):
        GLib.idle_add(lambda: self._request_stop() or False)

    def quit(self, _signum):
        self._request_stop()  # Never legacy resume, sampling, mode or persistence.
