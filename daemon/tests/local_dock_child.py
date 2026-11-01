# SPDX-License-Identifier: GPL-2.0-or-later

"""Popen-owned fake/private-bus child for the real standalone launcher."""

import grp
import json
import os
from pathlib import Path
import signal
import sys
import threading
from unittest.mock import patch

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from daemon.tests.local_dock_fakes import Monitor
from openrazer._fake_driver import FakeDevice
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.local_dock_runner import LocalDockRunner
from openrazer_daemon.misc.dock_transport import _Sysfs
from openrazer_daemon.misc.local_dock_config import LocalDockOptions
from openrazer_daemon.misc.local_dock_daemon import LocalDockDaemon
from openrazer_daemon.misc.local_dock_process import LocalDockProcess
from pylib.tests.integration_tests.test_dock_discovery import PipeNotifications


def emit(event, **values):
    print(json.dumps({'event': event, **values}), flush=True)


class Controller(dbus.service.Object):
    def __init__(self, bus, root, mode):
        super().__init__(bus, '/test/local')
        self.root, self.mode = root, mode
        self.release = threading.Event()
        self.waiters, self.writes = [], []
        self.daemon: LocalDockDaemon | None = None
        self.runner: LocalDockRunner | None = None
        self.monitor_opened = self.cleanup_reads = 0
        self.closing = False

    @dbus.service.method('test.local', out_signature='s')
    def report(self):
        runner, daemon = self.runner, self.daemon
        process = None if runner is None else runner.process
        publication = None if process is None else process.publication
        return json.dumps({
            'quarantined': False if runner is None else runner.quarantined,
            'stopping': False if daemon is None else daemon._stopping,
            'closed': False if daemon is None else daemon._closed,
            'native_connected': publication is not None and publication.bus is not None and publication.bus.get_is_connected(),
            'signals_owned': runner is not None and runner.signals is not None and bool(runner.signals._leases)
            and all(signal.getsignal(number) is runner.signals._handler for number in runner.signals._leases),
            'monitor_opened': self.monitor_opened, 'writes': self.writes,
            'cleanup_reads': self.cleanup_reads,
        })

    @dbus.service.method('test.local')
    def releaseWorker(self):
        self.release.set()

    @dbus.service.method('test.local', out_signature='b', async_callbacks=('reply', 'failure'))
    def settle(self, reply, failure):
        def run():
            try:
                manager = self.daemon._candidate_dock_discovery
                with self.daemon._device_lock:
                    entries = list(manager._entries.values())
                if len(entries) != 1:
                    raise RuntimeError('Expected one fake dock parent')
                entry = entries[0]
                entry.registration_worker.join(5)
                if entry.registration_worker.is_alive() or entry.identity is None:
                    raise RuntimeError('Fake parent registration did not drain')
                future = manager.notify(entry.epoch)
                if future is not None:
                    future.result(5)
                for _ in range(20):
                    with self.daemon._device_lock:
                        workers = list(manager._workers | manager.children._workers)
                    if not workers:
                        break
                    for worker in workers:
                        worker.join(5)
                        if worker.is_alive():
                            raise RuntimeError('Fake verification did not drain')
            except BaseException:
                GLib.idle_add(lambda: failure(dbus.DBusException('Fake settle failed')) or False)
            else:
                GLib.idle_add(lambda: reply(True) or False)
        worker = threading.Thread(target=run, name='local-test-settle')
        self.waiters.append(worker)
        worker.start()


def main():
    assert os.environ.get('OPENRAZER_FAKE_TEST_BUS') == '1'
    root, mode = Path(sys.argv[1]), sys.argv[2]
    assert root.is_relative_to(Path(os.environ['TMPDIR']))
    dbus.mainloop.glib.threads_init()
    bus = dbus.bus.BusConnection(os.environ['DBUS_SESSION_BUS_ADDRESS'], mainloop=dbus.mainloop.glib.DBusGMainLoop())
    control = Controller(bus, root, mode)
    fake = FakeDevice('razermousedockpro', serial='DOCK123\n', tmp_dir=str(root / 'drivers'))
    fake.set('mouse_connected', '1\n')
    fake.set('mouse_identity', '1:1:1:1:00e8:NAGA123\n')
    fake.set('mouse_poll_rate', '1:1:1:1:00e8:NAGA123:1000\n')
    fake.set('mouse_dpi', '1:1:1:1:00e8:NAGA123:800:800\n')
    before = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}

    class FakeDaemon(LocalDockDaemon):
        def __init__(self, *args):
            super().__init__(*args)
            self._test_dir = str(root / 'drivers')

        def _init_udev_monitor(self):
            if mode == 'startup-block':
                emit('startup-blocked')
                if not control.release.wait(15):
                    raise RuntimeError('Missing startup release')
            control.monitor_opened += 1
            self._udev_observer = Monitor()
            self._udev_observer.open()
            self._udev_context = self._udev_observer.context
            self._candidate_dock_discovery._watcher_factory = PipeNotifications

        def _load_devices(self, **kwargs):
            super()._load_devices(**kwargs)
            if mode == 'partial-fail':
                raise RuntimeError('Injected partial initialization failure')

        def close(self):
            control.closing = True
            if mode == 'cleanup-block':
                emit('cleanup-blocked')
                if not control.release.wait(15):
                    raise RuntimeError('Missing cleanup release')
            if mode == 'cleanup-fail':
                emit('cleanup-failed')
                raise OSError('Injected failed cleanup')
            return super().close()

    class ObservedRunner(LocalDockRunner):
        announced = False

        def _pulse(self):
            if self.process is not None and self.process.ready.is_set() and not self.announced:
                self.announced = True
                emit('ready')
            return super()._pulse()

    def read(io, name):
        if control.closing:
            control.cleanup_reads += 1
            raise AssertionError('Cleanup-time fake device query')
        return original_read(io, name)

    def write(io, name, payload):
        control.writes.append(name)
        return original_write(io, name, payload)

    original_read, original_write = _Sysfs.read, _Sysfs.write
    options = LocalDockOptions(os.environ['DBUS_SESSION_BUS_ADDRESS'], str(root / 'local.conf'), str(root / 'intent.json'),
                               grp.getgrgid(os.getgid()).gr_name, True)

    def daemon_factory(*args):
        backend = FakeDaemon(*args)
        control.daemon = backend
        return backend

    runner = ObservedRunner(options, process_factory=lambda values: LocalDockProcess(values, daemon_factory=daemon_factory))
    control.runner = runner
    emit('controller', owner=str(bus.get_unique_name()))
    with patch.object(_Sysfs, 'read', read), patch.object(_Sysfs, 'write', write), \
            patch.object(RazerDevice, 'set_device_mode', side_effect=AssertionError('Mode write')), \
            patch.object(RazerDevice, 'resume_device', side_effect=AssertionError('Resume')):
        result = runner.run()
    for worker in control.waiters:
        worker.join(5)
        assert not worker.is_alive()
    assert all(signal.getsignal(number) == previous for number, previous in before.items())
    emit('finished', result=result, report=json.loads(control.report()),
         native_busnames=0 if runner.process.publication is None else len(runner.process.publication.bus._bus_names))
    control.remove_from_connection()
    bus.close()
    fake.close()
    return result


if __name__ == '__main__':
    raise SystemExit(main())
