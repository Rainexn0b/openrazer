# SPDX-License-Identifier: GPL-2.0-or-later

"""Shared direct-device registration primitives, separate from transport profiles."""

import time


def read_registration_serial(device, attempts=1, retry_delay=0):
    """Preserve startup's three serial reads and hotplug's single-read policy."""
    for _ in range(attempts):
        serial = device.get_serial()
        if serial:
            return serial
        if retry_delay:
            time.sleep(retry_delay)
    return ''
