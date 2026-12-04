# SPDX-License-Identifier: GPL-2.0-or-later

"""USB/HID lifetime fence, never evdev, scans or reconnect-driven pairing."""

from pyudev import Context, Monitor

from openrazer_daemon.misc.local_dock_monitor import LocalDockMonitor


class LocalPairingMonitor(LocalDockMonitor):
    def open(self):
        if self._entered:
            raise RuntimeError('Local pairing monitor is one-shot')
        self._entered = True
        self.context = Context()
        self.monitor = Monitor.from_netlink(self.context)
        self.monitor.filter_by(subsystem='usb')
        self.monitor.filter_by(subsystem='hid')
        self.monitor.start()  # Queue physical changes before first inventory.

    def retire(self):
        self._stop.set()
