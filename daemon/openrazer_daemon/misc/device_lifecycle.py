# SPDX-License-Identifier: GPL-2.0-or-later

"""Shared direct-device registration primitives, separate from transport profiles."""

import time
import logging


class ConstructionResources:
    """LIFO rollback of acquired resources, without querying unavailable hardware."""

    def __init__(self):
        self.callbacks = []

    def own(self, callback):
        self.callbacks.append(callback)

    def close(self, logger):
        while self.callbacks:
            callback = self.callbacks.pop()
            try:
                callback()
            except Exception as err:
                logger.warning('Could not release a device resource: %s', err)


def own_cleanup(device, callback):
    resources = getattr(device, '_construction_resources', None)
    if isinstance(resources, ConstructionResources):
        resources.own(callback)


def construct_device(device_class, **kwargs):
    # Keep callable factories useful for tests. Physical registry entries are
    # RazerDevice classes with standard allocation (no custom __new__).
    from openrazer_daemon.hardware.device_base import RazerDevice
    if not isinstance(device_class, type) or not issubclass(device_class, RazerDevice):
        return device_class(**kwargs)
    device = device_class.__new__(device_class)
    device._is_closed = True
    device._construction_resources = ConstructionResources()
    device._defer_dbus_registration = True
    try:
        device_class.__init__(device, **kwargs)
    except BaseException:
        release_device(device, rollback=True)
        raise
    return device


def release_device(device, rollback=False):
    logger = getattr(device, 'logger', logging.getLogger('razer'))
    resources = getattr(device, '_construction_resources', None)
    if isinstance(resources, ConstructionResources) and rollback:
        # Do not invoke subclass close() on an incompletely constructed object,
        # or issue close-time DPI/mode commands to a rejected candidate.
        device._is_closed = True
        resources.close(logger)
        return
    try:
        device.close()
    except Exception as err:
        logger.warning('Could not close a device: %s', err)
        if isinstance(resources, ConstructionResources):
            device._is_closed = True
            resources.close(logger)
    finally:
        if isinstance(resources, ConstructionResources):
            resources.callbacks.clear()
        try:
            if isinstance(resources, ConstructionResources):
                device._unpublish_dbus()
            else:
                device.remove_from_connection()
        except Exception as err:
            logger.warning('Could not unpublish a device: %s', err)


def read_registration_serial(device, attempts=1, retry_delay=0):
    """Preserve startup's three serial reads and hotplug's single-read policy."""
    for _ in range(attempts):
        serial = device.get_serial()
        if serial:
            return serial
        if retry_delay:
            time.sleep(retry_delay)
    return ''
