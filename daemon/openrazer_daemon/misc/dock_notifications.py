# SPDX-License-Identifier: GPL-2.0-or-later

"""Stoppable passive sysfs notifications. Never read RF-verifying identity here."""

import os
import select
import threading


class DockNotifications:
    def __init__(self, descriptor, changed, *, poll_factory=select.poll):
        # Takes ownership immediately; close is also valid before start.
        self._descriptor, self._changed = descriptor, changed
        self._poll_factory = poll_factory
        self._stop = threading.Event()
        self.thread = None

    def request_stop(self):
        self._stop.set()  # No device/pipe I/O or joins under collection locks.

    def _acknowledge(self):
        try:
            os.lseek(self._descriptor, 0, os.SEEK_SET)
            os.read(self._descriptor, 256)  # Passive only; value equality is NOT deduplication.
        except OSError:
            pass  # Unknown is a verification request, not a confirmed removal.

    def run(self):
        if self._stop.is_set():
            return
        poll = self._poll_factory()
        poll.register(self._descriptor, select.POLLPRI | select.POLLERR | select.POLLHUP)
        self._acknowledge()
        self._changed()  # Initial verification, even when the passive read is unknown.
        while not self._stop.is_set():
            # A bounded poll wait permits stop without writing a wake FD under
            # collection locks. Timeouts do not read files or request RF retries.
            events = poll.poll(200)
            if self._stop.is_set():
                break
            if events:
                self._acknowledge()
                self._changed()
                if any(mask & (select.POLLHUP | select.POLLNVAL) for _, mask in events):
                    break  # Lost watcher is not proof that a mouse disconnected.

    def close(self):
        self.request_stop()
        if self.thread is threading.current_thread():
            raise RuntimeError('Dock watcher cannot join itself')
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join()
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)
