# SPDX-License-Identifier: GPL-2.0-or-later

"""Preserve fix3's Naga identity policy at owned construction's serial boundary.

Duplicate/epoch/quarantine ownership stays in DeviceLifecycle. This guard only
rejects unusable Naga serials before that reservation and any mode/resources.
Other physical profiles keep their existing generated-serial policy.
"""

import errno
import re


def is_trustworthy_naga_serial(serial):
    return isinstance(serial, str) and re.fullmatch(r'[A-Z0-9]{1,22}', serial) is not None


def guard_serial_reservation(device_class, reserve_serial):
    if (getattr(device_class, 'USB_VID', None) != 0x1532
            or getattr(device_class, 'USB_PID', None) not in (0x00E7, 0x00E8)):
        return reserve_serial

    def reserve(serial):
        from openrazer_daemon.hardware.device_base import DeviceNotReadyError
        if not is_trustworthy_naga_serial(serial):
            raise DeviceNotReadyError(errno.EAGAIN, 'Device serial not ready')
        if reserve_serial is not None:
            reserve_serial(serial)

    return reserve
