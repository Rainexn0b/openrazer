# SPDX-License-Identifier: GPL-2.0-or-later

"""Main-thread native leases, held through blocked or failed cohort teardown."""

import signal
import threading


class LocalDockSignals:
    def __init__(self, stopped):
        self.stopped = stopped
        self._handler = self._handle
        self._leases = {}
        self.failed = False
        self.cleanup_failed = False

    def _handle(self, _number, _frame):
        self.stopped()

    def claim(self):
        if threading.current_thread() is not threading.main_thread() or self._leases or self.failed:
            raise RuntimeError('Local signal leases require a fresh main-thread owner')
        numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        previous = {number: signal.getsignal(number) for number in numbers}
        if any(value not in (signal.SIG_DFL, signal.SIG_IGN, signal.default_int_handler) for value in previous.values()):
            raise RuntimeError('Local daemon cannot replace custom signal handlers')
        try:
            for number, value in previous.items():
                self._leases[number] = value  # Own even an uncertain registration.
                signal.signal(number, self._handler)
        except BaseException:
            self.failed = True
            try:
                self.close()
            except BaseException:
                self.cleanup_failed = True
                raise
            raise

    def close(self):
        restored = []
        try:
            for number, previous in self._leases.items():
                current = signal.getsignal(number)
                if current is not self._handler and current != previous:
                    raise RuntimeError('Local signal lease was externally replaced')
                signal.signal(number, previous)
                restored.append(number)
        except BaseException:
            self.failed = True
            self.cleanup_failed = True
            for number in restored:
                if signal.getsignal(number) == self._leases[number]:
                    signal.signal(number, self._handler)
            raise
        self._leases.clear()
