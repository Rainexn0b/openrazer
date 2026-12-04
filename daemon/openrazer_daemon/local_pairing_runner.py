# SPDX-License-Identifier: GPL-2.0-or-later

"""Foreground source-only pairing producer; never an installed default."""

import argparse
import logging
import os
import re
import sys
import threading

from gi.repository import GLib

from openrazer_daemon.misc.dock_pairing_types import valid_serial
from openrazer_daemon.misc.local_dock_signals import LocalDockSignals
from openrazer_daemon.misc.local_pairing_config import LocalPairingOptions
from openrazer_daemon.misc.local_pairing_process import LocalPairingProcess


def _preflight(options):
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('Pairing runner requires the main thread')
    options.preflight()
    # No address lists, alternate transports, automatic lookup or sudo context.
    value = options.address
    if (len(value) > 4096 or any(key in os.environ for key in ('SUDO_UID', 'SUDO_USER', 'PKEXEC_UID'))
            or not re.fullmatch(r'unix:(?:path=/|abstract=)(?:[a-zA-Z0-9_./-]|%[0-9a-fA-F]{2})+(?:,guid=[a-fA-F0-9]{32})?', value)
            or '%00' in value.lower()):
        raise ValueError('Pairing runner requires one explicit Unix bus address')


def _terminal_handoff(owner, serial):
    if not sys.stdout.isatty():
        raise RuntimeError('Pairing handoff needs an attended terminal')
    print(f'Producer owner: {owner}\nDock serial: {serial}', flush=True)


class LocalPairingRunner:
    """Own GLib and signal leases until the worker and its publication are joined."""

    def __init__(self, options, *, process_factory=LocalPairingProcess, handoff=_terminal_handoff):
        self.options, self._process_factory, self._handoff = options, process_factory, handoff
        self.process = self.loop = self.signals = None
        self.closed = self.quarantined = self._entered = False
        self._requested = self._dispatched = self._announced = self._failed = False
        self.result = 1

    def request_stop(self):
        # A Python signal can interrupt a GLib/native callback. Do not re-enter
        # process locks from that handler; the owned pulse delivers the stop.
        self._requested = True

    def _dispatch_stop(self):
        if self._requested and not self._dispatched and self.process is not None:
            self._dispatched = True
            self.process.request_stop()

    def run(self):
        if self._entered:
            raise RuntimeError('Pairing runner is one-shot')
        self._entered = True
        _preflight(self.options)
        if self._handoff is _terminal_handoff and not sys.stdout.isatty():
            raise RuntimeError('Pairing runner requires an attended terminal')
        self.loop = GLib.MainLoop()
        self.signals = LocalDockSignals(self.request_stop)
        # The pulse removes itself only after a joined teardown, including
        # restoration of the native signal leases.
        if not GLib.timeout_add(50, self._pulse):
            raise RuntimeError('Pairing runner could not own its GLib pulse')
        try:
            self.signals.claim()
            if not self._requested:
                self.process = self._process_factory(self.options)
                if not self._requested:
                    self.process.start()
        except BaseException:
            self._failed = True
            self.request_stop()
            if self.signals.cleanup_failed:
                self._quarantine()
        while not self.closed:
            try:
                self.loop.run()
            except (Exception, KeyboardInterrupt):
                pass
            if not self.closed:
                self.request_stop()
                self._quarantine()  # External loop exit cannot prove teardown.
        return self.result

    def _announce(self):
        if self._announced or self._requested or not self.process.ready.is_set():
            return
        registration = self.process.daemon.registration
        bus = self.process.publication.bus
        if not registration.current() or not bus.get_is_connected():
            return  # An already retired owner cannot provide a new handoff.
        owner, serial = bus.get_unique_name(), registration.serial  # Cached; no RPC or sysfs.
        if type(owner) is not str or not re.fullmatch(r':[0-9]+\.[0-9]+', owner) or not valid_serial(serial):
            raise ValueError('Pairing owner or dock registration is invalid')
        if not self._requested and registration.current():
            self._announced = True
            self._handoff(owner, serial)

    def _pulse(self):
        try:
            self._dispatch_stop()
            if self.quarantined:
                return True
            if self.process is not None and self.process.quarantined:
                self._quarantine()
                return True
            if self.process is None or self.process.worker is None:
                self._finish(int(self._failed))
                return False
            if self.process.done.is_set():
                if not self.process.worker.is_alive():
                    self.process.join()
                    self._finish(int(self._failed or self.process.failed))
                    return False
            else:
                try:
                    self._announce()
                except Exception:
                    self._failed = True
                    logging.getLogger(__name__).error('Pairing handoff failed; stopping the local owner.')
                    self.request_stop()
                    self._dispatch_stop()
        except BaseException:
            self.request_stop()
            self._quarantine()
        return True

    def _finish(self, result):
        self.loop.quit()  # If signal restoration fails, run() resumes the retained loop.
        self.signals.close()
        self.result, self.closed = result, True

    def _quarantine(self):
        if not self.quarantined:
            self.quarantined = True
            logging.getLogger(__name__).error('Pairing producer cleanup is unproven; owners and dispatcher retained.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--candidate', action='store_true', required=True)
    parser.add_argument('--pairing', action='store_true', required=True)
    parser.add_argument('--address', required=True)
    parser.add_argument('--config', required=True)
    parser.add_argument('--access-group', required=True)
    args = parser.parse_args(argv)
    options = LocalPairingOptions(args.address, args.config, args.access_group, candidate=args.candidate, pairing=args.pairing)
    try:
        return LocalPairingRunner(options).run()
    except (Exception, KeyboardInterrupt):
        logging.getLogger(__name__).error('Local pairing producer could not start.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
