# SPDX-License-Identifier: GPL-2.0-or-later

"""Owned private-bus child using the foreground runner with synthetic USB/files."""

import grp
import json
import os
from pathlib import Path
import signal
import sys
import threading
from unittest.mock import patch

import dbus.bus
import dbus.mainloop.glib
import dbus.service

from daemon.tests.local_pairing_fakes import PairingMonitor
from openrazer_daemon.local_pairing_runner import LocalPairingRunner
from openrazer_daemon.misc.dock_transport import _Sysfs
from openrazer_daemon.misc.local_pairing_config import LocalPairingOptions
from openrazer_daemon.misc.local_pairing_process import LocalPairingProcess


def emit(event, **values):
    print(json.dumps({'event': event, **values}), flush=True)


class Control(dbus.service.Object):
    def __init__(self, bus, monitor, runner, release, io):
        super().__init__(bus, '/test/pairing_runner')
        self.monitor, self.runner, self.release, self.io = monitor, runner, release, io

    def state(self):
        owner = self.runner.process
        publication = None if owner is None else owner.publication
        native = None if publication is None else publication.bus
        leases = self.runner.signals
        return {'retired': self.monitor.retired, 'closed': self.monitor.closed,
                'connected': native is not None and native.get_is_connected(),
                'quarantined': self.runner.quarantined,
                'signals': leases is not None and bool(leases._leases)
                and all(signal.getsignal(number) is leases._handler for number in leases._leases),
                **self.io}

    @dbus.service.method('test.pairing_runner', out_signature='s')
    def report(self):
        return json.dumps(self.state())

    @dbus.service.method('test.pairing_runner')
    def releaseWork(self):
        self.release.set()

    @dbus.service.method('test.pairing_runner')
    def physicalEvent(self):
        self.monitor.changed(self.monitor.inventory.usb)


def main():
    assert os.environ.get('OPENRAZER_FAKE_TEST_BUS') == '1'
    root, mode = Path(sys.argv[1]), sys.argv[2]
    assert root.is_relative_to(Path(os.environ['TMPDIR']))
    address = os.environ['DBUS_SESSION_BUS_ADDRESS']
    release = threading.Event()
    io = {'reads': [], 'writes': [], 'cleanup_io': 0}

    def hold(event):
        emit(event)
        if not release.wait(12):
            raise RuntimeError('Missing fixture release')

    class Monitor(PairingMonitor):
        def open(self):
            if mode == 'startup-block':
                hold('startup-blocked')
            super().open()

        def close(self):
            if mode == 'cleanup-fail':
                emit('cleanup-failed')
                raise OSError('Private synthetic cleanup error')
            super().close()

    monitor = Monitor(root, [])
    original_read, original_write = _Sysfs.read, _Sysfs.write
    state = Path(monitor.inventory.control.sys_path) / 'pairing_state'

    def read(transport, name):
        if monitor.retired:
            io['cleanup_io'] += 1
            raise AssertionError('Pairing shutdown must not query hardware')
        io['reads'].append(name)
        return original_read(transport, name)

    def write(transport, name, payload):
        if monitor.retired:
            io['cleanup_io'] += 1
            raise AssertionError('Pairing shutdown must not dispatch writes')
        io['writes'].append(name)
        if mode == 'scan-block':
            hold('scan-blocked')
        original_write(transport, name, payload)
        _, instance, scan, *_ = payload.decode().strip().split(':')
        if name != 'pairing_scan':
            raise AssertionError('The runner fixture permits only a synthetic scan')
        state.write_text(f'1:{instance}:{int(scan) + 1}:2:1:00e8:0:-\n')

    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    options = LocalPairingOptions(address, str(root / 'pairing.conf'), grp.getgrgid(os.getgid()).gr_name, True, True)
    runner = LocalPairingRunner(options, process_factory=lambda values: LocalPairingProcess(values, monitor_factory=monitor.factory),
                                handoff=lambda owner, serial: emit('ready', owner=owner, serial=serial))
    dbus.mainloop.glib.threads_init()
    bus = dbus.bus.BusConnection(address, mainloop=dbus.mainloop.glib.DBusGMainLoop())
    controller = Control(bus, monitor, runner, release, io)
    emit('controller', owner=str(bus.get_unique_name()))
    with patch.object(_Sysfs, 'read', read), patch.object(_Sysfs, 'write', write):
        result = runner.run()
    assert all(signal.getsignal(number) == handler for number, handler in before.items())
    emit('finished', result=result, report=controller.state())
    controller.remove_from_connection()
    bus.close()
    return result


if __name__ == '__main__':
    raise SystemExit(main())
