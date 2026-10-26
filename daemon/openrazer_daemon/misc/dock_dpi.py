# SPDX-License-Identifier: GPL-2.0-or-later

"""Bounded passive DPI samples; no discovery, RF getter, restore or persistence.

Each job retains an exact child and runs under its lifecycle route gate. Explicit
DPI/stage operations fence the cached sequence afterwards, including reports
received during their I/O. Failure to sample a fence rebases by discarding the
next sample, never by adopting a possibly older cached value as a new observation.
"""

from concurrent.futures import Future
import errno

from openrazer_daemon.misc.dock_transport import DockSetting


class DockDPIAnnouncements:
    def __init__(self, lifecycle):
        self.lifecycle = lifecycle
        self._pending = {}

    def notify(self, parent):
        owner = self.lifecycle
        with owner.state.lock:
            entry = owner._parents.get(parent.route.device_id)
            child = None if entry is None else entry.child
            if entry is None or entry.identity is not parent or child is None or owner._ready(entry, child) is None:
                return None
            if entry in self._pending:
                future, _ = self._pending[entry]
                self._pending[entry] = future, True
                return future
            if len(self._pending) >= 16:
                return owner._failed(OSError(errno.EBUSY, 'Passive DPI admission is full'))
            future = Future()
            self._pending[entry] = future, False

            def released():
                _, dirty = self._pending.pop(entry)
                if dirty:
                    self.notify(parent)  # Called under shared lock, after every Future callback.
            return owner._start_worker(entry, future, lambda _entry: self._read(entry, child), lambda: None, released)

    def _sample(self, entry, child):
        owner = self.lifecycle
        owner._check_setting(entry, child, child.identity)
        try:
            return child.session.dpi_observation()
        except OSError as error:
            owner.logger.debug('Passive dock DPI unavailable: %s', error)
            return None

    def _read(self, entry, child):
        owner = self.lifecycle
        sample = self._sample(entry, child)
        with owner.state.lock:
            owner._check_setting(entry, child, child.identity)
            if sample is None:
                owner.settings.forget_announced_dpi(child.identity)
                return None
            sequence, values = sample
            if child.dpi_rebase:
                child.dpi_sequence = max(child.dpi_sequence, sequence)
                child.dpi_rebase = False  # Do not publish this potentially old sample.
            elif sequence > child.dpi_sequence:
                child.dpi_sequence = sequence
                owner.settings.observe(child.identity, DockSetting.DPI, values, announced=True)
            return owner.settings.snapshot(child.identity, DockSetting.DPI)

    def fence(self, entry, child):
        sample = self._sample(entry, child)
        with self.lifecycle.state.lock:
            self.lifecycle._check_setting(entry, child, child.identity)
            child.dpi_rebase = sample is None
            if sample is not None:
                child.dpi_sequence = max(child.dpi_sequence, sample[0])
            self.lifecycle.settings.forget_announced_dpi(child.identity)
