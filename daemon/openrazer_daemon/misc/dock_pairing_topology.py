# SPDX-License-Identifier: GPL-2.0-or-later

"""Worker-only physical USB/HID inventory, never event names or RF discovery.

The caller owns the pyudev context and starts its removal monitor before capture.
There is no implicit context, pathname fallback or live enumeration at allocation.
Kernel pairing state independently fences its control/notification instance.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat

from openrazer_daemon.misc.dock_pairing_types import PairingError


@dataclass(frozen=True)
class PairingPhysicalDock:
    device_id: str
    paths: tuple = field(repr=False)  # USB ancestor, control HID, notification HID.
    stamps: tuple = field(repr=False)


def _attribute(device, name, width):
    value = device.attributes.get(name)
    if type(value) is not bytes or not re.fullmatch(rb'[0-9a-fA-F]{' + str(width).encode() + rb'}', value):
        raise PairingError('NotReady')
    return int(value, 16)


def _path(device):
    path = device.sys_path
    if type(path) is not str or not Path(path).is_absolute() or str(Path(path).resolve(strict=True)) != path:
        raise PairingError('NotReady')
    return path


def _stamp(path):
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        raise PairingError('NotReady')
    return info.st_dev, info.st_ino


class PairingTopology:
    def __init__(self, context):
        if not callable(getattr(context, 'list_devices', None)):
            raise ValueError('Pairing requires an explicitly owned USB/HID inventory')
        self._context = context

    def capture(self):
        try:
            return self._capture()
        except PairingError:
            raise
        except Exception:
            raise PairingError('NotReady') from None

    def _capture(self):
        docks = []
        for device in self._context.list_devices(subsystem='usb', DEVTYPE='usb_device'):
            if device.subsystem != 'usb' or device.device_type != 'usb_device' or device.is_initialized is not True:
                raise PairingError('NotReady')
            if _attribute(device, 'idVendor', 4) != 0x1532:
                continue
            pid = _attribute(device, 'idProduct', 4)
            if pid in (0xe7, 0xe8):
                raise PairingError('Conflict')  # Includes receiver-present/mouse-asleep.
            if pid == 0xa4:
                docks.append(device)
        if len(docks) != 1:
            raise PairingError('Conflict' if docks else 'NotReady')
        usb = docks[0]
        usb_path = _path(usb)
        siblings = {0: [], 1: []}
        for device in self._context.list_devices(subsystem='hid'):
            ancestor = device.find_parent('usb', 'usb_device')
            if ancestor is None or ancestor.sys_path != usb_path:
                continue
            if (_attribute(ancestor, 'idVendor', 4), _attribute(ancestor, 'idProduct', 4)) != (0x1532, 0xa4):
                raise PairingError('NotReady')
            interface = device.find_parent('usb', 'usb_interface')
            if interface is None or interface.find_parent('usb', 'usb_device').sys_path != usb_path:
                raise PairingError('NotReady')
            number = _attribute(interface, 'bInterfaceNumber', 2)
            if number not in siblings:
                continue
            if (device.subsystem != 'hid' or device.is_initialized is not True or device.driver != 'razeraccessory'
                    or not re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}', device.sys_name, re.ASCII)):
                raise PairingError('NotReady')
            if number == 0 and _attribute(interface, 'bInterfaceProtocol', 2) != 2:
                raise PairingError('NotReady')
            if number == 1:
                endpoints = [child for child in interface.children if child.subsystem == 'usb' and child.device_type == 'usb_endpoint']
                if (_attribute(interface, 'bNumEndpoints', 2) != 1 or len(endpoints) != 1
                        or _attribute(endpoints[0], 'bEndpointAddress', 2) != 0x82
                        or _attribute(endpoints[0], 'bmAttributes', 2) & 3 != 3):
                    raise PairingError('NotReady')
            siblings[number].append(device)
        if any(len(nodes) != 1 for nodes in siblings.values()):
            raise PairingError('NotReady')
        control, notification = siblings[0][0], siblings[1][0]
        paths = (usb_path, _path(control), _path(notification))
        if len(set(paths)) != 3:
            raise PairingError('NotReady')
        return PairingPhysicalDock(control.sys_name, paths, tuple(_stamp(path) for path in paths))

    def check(self, expected, pins):
        if not isinstance(expected, PairingPhysicalDock) or type(pins) is not tuple or len(pins) != 3:
            raise PairingError('InvalidArgument')
        current = self.capture()
        if current != expected:
            raise PairingError('StaleRegistration')
        try:
            for descriptor, stamp in zip(pins, expected.stamps):
                info = os.fstat(descriptor)
                if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != stamp:
                    raise PairingError('StaleRegistration')
        except OSError:
            raise PairingError('StaleRegistration') from None
        return True
