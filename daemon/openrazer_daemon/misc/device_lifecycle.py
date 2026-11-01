# SPDX-License-Identifier: GPL-2.0-or-later

"""Shared direct-device registration primitives, separate from transport profiles."""

import time
import logging
import errno
import threading
from dataclasses import dataclass, field
from itertools import count

from openrazer_daemon.misc.serial_identity import guard_serial_reservation


_SERIAL_COUNTER_LOCK = threading.Lock()


def allocate_unknown_serial(counter, key):
    with _SERIAL_COUNTER_LOCK:
        index = counter.get(key, 0)
        counter[key] = index + 1
        return index


class DiscoveryCancelled(OSError):
    def __init__(self):
        super().__init__(errno.ECANCELED, 'Device discovery was retired')


@dataclass(eq=False)
class DiscoveryGeneration:
    device_id: str
    sys_path: str
    generation: int
    cancelled: threading.Event = field(default_factory=threading.Event)
    serial: str = ''
    published: bool = False

    def check(self):
        if self.cancelled.is_set():
            raise DiscoveryCancelled()


@dataclass
class DiscoveryEvent:
    device: object
    epoch: DiscoveryGeneration

    def __getattr__(self, name):
        return getattr(self.device, name)


class DeviceLifecycle:
    """Bookkeeping only under the collection lock; all I/O uses per-route gates.

    A route generation starts when an add is observed, not when its delayed
    collector or retry eventually runs. Retiring it fences both queued and
    in-flight construction. Serial claims survive retirement until cleanup drains.
    """

    def __init__(self):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.stopping = False
        self.epochs = {}
        self.gates = {}
        self.pending_retries = {}
        self.claims = {}
        self.quarantined = {}
        self.inflight = {}
        self.workers = set()
        self.discovery_workers = {}
        self._generations = count(1)

    def observe(self, device):
        with self.lock:
            if self.stopping:
                return None
            epoch = self.epochs.get(device.sys_name)
            if epoch is None:
                epoch = DiscoveryGeneration(device.sys_name, device.sys_path, next(self._generations))
                self.epochs[device.sys_name] = epoch
            return epoch

    def current(self, epoch):
        return not self.stopping and not epoch.cancelled.is_set() and self.epochs.get(epoch.device_id) is epoch

    def gate(self, device_id):
        with self.lock:
            return self.gates.setdefault(device_id, threading.RLock())

    def reserve_serial(self, epoch, serial, collection):
        from openrazer_daemon.hardware.device_base import DeviceNotReadyError
        with self.lock:
            if not self.current(epoch):
                raise DiscoveryCancelled()
            if epoch.serial and epoch.serial != serial:
                raise DeviceNotReadyError(errno.EAGAIN, 'Device serial changed during construction')
            owner = self.claims.get(serial)
            if (owner is not None and owner is not epoch) or serial in collection:
                raise DeviceNotReadyError(errno.EBUSY, 'Device serial is already owned')
            self.claims[serial] = epoch
            epoch.serial = serial

    def release_claim(self, epoch):
        with self.lock:
            if epoch not in self.quarantined and self.claims.get(epoch.serial) is epoch:
                del self.claims[epoch.serial]
                epoch.serial = ''

    def quarantine(self, epoch, device):
        with self.lock:
            self.quarantined[epoch] = device

    def retire(self, device_id):
        # Caller holds lock while detaching the matching collection registration.
        epoch = self.epochs.pop(device_id, None)
        if epoch is not None:
            epoch.cancelled.set()
        return epoch


class ConstructionResources:
    """LIFO rollback of acquired resources, without querying unavailable hardware."""

    def __init__(self):
        self.callbacks = []

    def own(self, callback):
        if callback not in self.callbacks:
            self.callbacks.append(callback)

    def close(self, logger):
        failed = []
        while self.callbacks:
            callback = self.callbacks.pop()
            try:
                callback()
            except Exception as err:
                logger.warning('Could not release a device resource: %s', err)
                failed.append(callback)
        self.callbacks.extend(reversed(failed))
        return not failed


def own_cleanup(device, callback):
    resources = getattr(device, '_construction_resources', None)
    if isinstance(resources, ConstructionResources):
        resources.own(callback)


def construct_device(device_class, *, epoch=None, reserve_serial=None, quarantine=None, publication=None, **kwargs):
    # Keep callable factories useful for tests. Physical registry entries are
    # RazerDevice classes with standard allocation (no custom __new__).
    from openrazer_daemon.hardware.device_base import RazerDevice
    if not isinstance(device_class, type) or not issubclass(device_class, RazerDevice):
        return device_class(**kwargs)
    device = device_class.__new__(device_class)
    device._is_closed = True
    device._construction_resources = ConstructionResources()
    device._defer_dbus_registration = True
    device._candidate_publication = publication
    device._construction_guard = epoch.check if epoch is not None else None
    device._reserve_serial = guard_serial_reservation(device_class, reserve_serial)
    try:
        if epoch is not None:
            epoch.check()
        device_class.__init__(device, **kwargs)
        if epoch is not None:
            epoch.check()
    except BaseException:
        if not release_device(device, rollback=True) and quarantine is not None:
            quarantine(device)
        raise
    return device


def release_device(device, rollback=False, logger=None):
    if logger is None:
        logger = getattr(device, 'logger', logging.getLogger('razer'))
    resources = getattr(device, '_construction_resources', None)
    if isinstance(resources, ConstructionResources) and rollback:
        # Do not invoke subclass close() on an incompletely constructed object,
        # or issue close-time DPI/mode commands to a rejected candidate.
        device._is_closed = True
        released = resources.close(logger)
        if getattr(device, '_locations', None):
            try:
                device._unpublish_dbus()
            except Exception as err:
                logger.warning('Could not unpublish a rejected device: %s', err)
                released = False
        return released
    released = True
    try:
        device.close()
    except Exception as err:
        logger.warning('Could not close a device: %s', err)
        released = False
        if isinstance(resources, ConstructionResources):
            device._is_closed = True
            released = resources.close(logger)
    finally:
        if released and isinstance(resources, ConstructionResources):
            resources.callbacks.clear()
        try:
            if isinstance(resources, ConstructionResources):
                device._unpublish_dbus()
            else:
                device.remove_from_connection()
        except Exception as err:
            logger.warning('Could not unpublish a device: %s', err)
            released = False
    return released


def read_registration_serial(device, attempts=1, retry_delay=0):
    """Preserve startup's three serial reads and hotplug's single-read policy."""
    for _ in range(attempts):
        serial = device.get_serial()
        if serial:
            return serial
        if retry_delay:
            time.sleep(retry_delay)
    return ''
