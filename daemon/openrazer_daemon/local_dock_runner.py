# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit source-only Dock Pro settings launcher, never an installed default.

No package, activation file, service unit, ordinary CLI or configuration selects
this runner. Only fake/private-bus validation is automatic. Live use requires a
separately attended checkpoint; this launcher does not stop services/load modules.
"""

import argparse
import logging

from gi.repository import GLib

from openrazer_daemon.misc.local_dock_config import LocalDockOptions
from openrazer_daemon.misc.local_dock_process import LocalDockProcess
from openrazer_daemon.misc.local_dock_signals import LocalDockSignals


class LocalDockRunner:
    def __init__(self, options, *, process_factory=LocalDockProcess):
        self.options, self.process_factory = options, process_factory
        self.process = self.signals = self.loop = None
        self.closed = self.quarantined = self._entered = False
        self._pulse_token = None
        self._requested = False
        self.result = 1

    def request_stop(self):
        self._requested = True
        if self.process is not None:
            self.process.request_stop()

    def run(self):
        if self._entered:
            raise RuntimeError('Local runner is one-shot')
        self._entered = True
        self.options.preflight()
        self.loop = GLib.MainLoop()
        self.signals = LocalDockSignals(self.request_stop)
        try:
            self._pulse_token = GLib.timeout_add(50, self._pulse)
            if not self._pulse_token:
                raise RuntimeError('Local dispatcher pulse could not be owned')
            self.signals.claim()
            self.process = self.process_factory(self.options)
            if self._requested:
                self.process.request_stop()
            self.process.start()
        except BaseException:
            self.request_stop()
            if self.signals.cleanup_failed:
                self._quarantine()
            elif self.process is None or self.process.worker is None:
                self._finish(1)
        while not self.closed:
            self.loop.run()
            if not self.closed:
                self.request_stop()
                self._quarantine()  # An unsolicited loop quit is not resource proof.
        return self.result

    def _pulse(self):
        if self.quarantined:
            return True
        if self.process is not None and self.process.done.is_set():
            try:
                self.process.join()
            except BaseException:
                self._quarantine()
            else:
                self._finish(int(self.process.failed))
        return not self.closed

    def _finish(self, result):
        try:
            self.signals.close()  # Worker, candidate managers, bus and exports are joined first.
            if self._pulse_token is not None:
                if not GLib.source_remove(self._pulse_token):
                    raise RuntimeError('Local pulse ownership was lost')
                self._pulse_token = None
        except BaseException:
            self._quarantine()
            return
        self.result, self.closed = result, True
        self.loop.quit()

    def _quarantine(self):
        if not self.quarantined:
            self.quarantined = True
            logging.getLogger(__name__).error('Local dock cleanup failed; owners and dispatcher retained.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', action='store_true', required=True)
    parser.add_argument('--address', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--intent', required=True)
    parser.add_argument('--access-group', required=True)
    args = parser.parse_args(argv)
    options = LocalDockOptions(args.address, args.config, args.intent, args.access_group, args.candidate)
    try:
        return LocalDockRunner(options).run()
    except (Exception, KeyboardInterrupt):
        logging.getLogger(__name__).error('Local dock launcher could not start.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
