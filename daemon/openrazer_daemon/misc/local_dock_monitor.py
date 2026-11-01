# SPDX-License-Identifier: GPL-2.0-or-later

"""Owned bounded HID-event watcher; no evdev access or unowned observer pipes."""

import threading

from pyudev import Context, Monitor


class LocalDockMonitor:
    def __init__(self, changed, failed):
        self.changed, self.failed = changed, failed
        self.context = self.monitor = self.worker = None
        self._stop = threading.Event()
        self._entered = self._closed = False
        self._start_uncertain = False

    def open(self):
        if self._entered:
            raise RuntimeError('Local HID monitor is one-shot')
        self._entered = True
        self.context = Context()
        self.monitor = Monitor.from_netlink(self.context)
        self.monitor.filter_by(subsystem='hid')
        self.monitor.start()  # Enable queued notifications before initial inventory.

    def start(self):
        if self._closed or self.monitor is None or self.worker is not None:
            raise RuntimeError('Local HID monitor is not startable')
        if self._stop.is_set():
            return
        self.worker = threading.Thread(target=self._run, name='razer-local-hid')
        try:
            self.worker.start()
        except BaseException:
            self._start_uncertain = True
            self._stop.set()
            raise

    def _run(self):
        try:
            while not self._stop.is_set():
                device = self.monitor.poll(timeout=0.2)
                if device is not None and not self._stop.is_set():
                    self.changed(device)
        except BaseException:
            self.failed()

    def close(self):
        self._stop.set()
        if self._start_uncertain:
            raise RuntimeError('Local HID worker start remains uncertain')
        if self.worker is threading.current_thread():
            raise RuntimeError('Local HID monitor cannot join itself')
        if self.worker is not None and self.worker.ident is not None:
            self.worker.join()
        # pyudev's public native lifetimes own the monitor/context FDs. Never
        # close their borrowed descriptors manually or mutate native internals.
        self.monitor = self.context = None
        self._closed = True
