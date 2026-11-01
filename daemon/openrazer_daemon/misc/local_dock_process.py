# SPDX-License-Identifier: GPL-2.0-or-later

"""One owned startup/lifetime worker; cleanup failure retains the whole cohort."""

import threading

from openrazer_daemon.misc.device_lifecycle import DiscoveryCancelled
from openrazer_daemon.misc.local_dock_daemon import LocalDockDaemon
from openrazer_daemon.misc.local_dock_publication import LocalDockPublication


class LocalDockProcess:
    def __init__(self, options, *, publication_factory=LocalDockPublication, daemon_factory=LocalDockDaemon):
        self.options = options
        self.publication_factory, self.daemon_factory = publication_factory, daemon_factory
        self.publication = self.daemon = self.worker = None
        self.ready, self.done, self._stop = threading.Event(), threading.Event(), threading.Event()
        self._lock = threading.RLock()
        self._entered = self._fence_failed = self.failed = self.quarantined = False
        self._start_uncertain = False

    def start(self):
        if self._entered:
            raise RuntimeError('Local daemon process is one-shot')
        self._entered = True
        self.options.preflight()
        self.worker = threading.Thread(target=self._run, name='razer-local-owner')
        try:
            self.worker.start()
        except BaseException:
            self.failed = True
            self._start_uncertain = True
            self.quarantined = True  # A failed native start is not proof that no thread entered.
            self.request_stop()
            self.done.set()
            raise

    def request_stop(self):
        self._stop.set()
        with self._lock:
            publication, daemon = self.publication, self.daemon
        try:
            if publication is not None:
                publication.retire()
            if daemon is not None:
                daemon.begin_close()
        except BaseException:
            self._fence_failed = True

    def _checkpoint(self):
        if self._stop.is_set():
            raise DiscoveryCancelled()

    def _run(self):
        try:
            self._checkpoint()
            publication = self.publication_factory(self.options.address, self.request_stop)
            with self._lock:
                self.publication = publication
            self._checkpoint()
            publication.acquire()
            self._checkpoint()
            daemon = self.daemon_factory(self.options, publication, self.request_stop)
            with self._lock:
                self.daemon = daemon
            self._checkpoint()
            daemon.initialize()
            self._checkpoint()
            self.ready.set()
            self._stop.wait()
        except DiscoveryCancelled:
            if not self._stop.is_set():
                self.failed = True
        except BaseException:
            self.failed = True
        finally:
            self.request_stop()
            clean = not (self._fence_failed or self._start_uncertain)
            if self.daemon is not None:
                try:
                    self.daemon.close()
                    self.failed |= self.daemon.failed
                except BaseException:
                    clean = False
            if clean and self.publication is not None:
                try:
                    self.publication.close()
                except BaseException:
                    clean = False
            self.quarantined = not clean
            self.failed |= not clean
            self.done.set()

    def join(self):
        if not self.done.is_set():
            raise RuntimeError('Local daemon owner has not finished')
        if self.quarantined:
            raise RuntimeError('Local daemon resources remain quarantined')
        if self.worker is not None and self.worker.ident is not None:
            self.worker.join()
