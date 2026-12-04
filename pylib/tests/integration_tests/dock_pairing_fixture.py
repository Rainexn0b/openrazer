# SPDX-License-Identifier: GPL-2.0-or-later

"""Real source composition/native bus around temporary fake USB and kernel files."""

import errno
import os
from pathlib import Path
import tempfile
import threading
import traceback

import dbus
import dbus.service

from daemon.tests.dock_pairing_topology_fakes import Node
from daemon.tests.local_pairing_fakes import PairingMonitor, options
from openrazer_daemon.misc.local_pairing_process import LocalPairingProcess


class PairingFixture(dbus.service.Object):
    def __init__(self, owner, monitor, loop, ready):
        self.owner, self.monitor, self.loop, self.ready = owner, monitor, loop, ready
        self.registration = owner.daemon.registration
        self.release = threading.Event()
        self.release.set()
        self.hold = self.fail_write = self.stored = False
        self.calls = []
        self.path = Path(monitor.inventory.control.sys_path)
        io = self.registration._control._io
        read, write = io.read, io.write

        def read_state(name):
            self.calls.append('read:' + name)
            return read(name)

        def write_state(name, payload):
            self.calls.append('write:' + name)
            if self.hold:
                self.hold = False
                self.ready.send('pairing-write-held')
                if not self.release.wait(8):
                    raise RuntimeError('Missing fake write release')
            write(name, payload)
            _, instance, scan, *_ = payload.decode().strip().split(':')
            if name == 'pairing_scan':
                state = f'1:{instance}:{int(scan) + 1}:2:1:00e8:0:-\n'
            elif name == 'pairing_select':
                self.stored = True
                state = f'1:{instance}:{scan}:5:0:31:NAGA123\n'
            elif self.stored:
                state = f'1:{instance}:{scan}:5:0:31:NAGA123\n'
            else:
                state = f'1:{instance}:{int(scan) + 1}:0:0:0:-\n'
            if self.fail_write:
                self.fail_write = False
                state = f'1:{instance}:{int(scan) + 1 if name == "pairing_scan" else scan}:6:0:0:-\n'
            (self.path / 'pairing_state').write_text(state)
            if ':6:' in state:
                raise OSError(errno.ETIMEDOUT, 'Synthetic lost ACK')

        io.read, io.write = read_state, write_state
        super().__init__(owner.publication.bus, '/test/pairing')

    @dbus.service.method('test.pairing', out_signature='b')
    def ping(self):
        return True

    @dbus.service.method('test.pairing', out_signature='as')
    def callsMade(self):
        return self.calls

    @dbus.service.method('test.pairing')
    def holdWrite(self):
        self.release.clear()
        self.hold = True

    @dbus.service.method('test.pairing')
    def releaseWrite(self):
        self.release.set()

    @dbus.service.method('test.pairing')
    def loseNextAck(self):
        self.fail_write = True

    @dbus.service.method('test.pairing')
    def attachWiredMetadata(self):
        inventory = self.monitor.inventory
        inventory.devices.append(Node(self.path.parent.parent.parent / 'wired', 'usb', 'usb_device', idVendor=b'1532', idProduct=b'00e7'))

    @dbus.service.method('test.pairing')
    def physicalEvent(self):
        self.monitor.changed(self.monitor.inventory.usb)

    @dbus.service.method('test.pairing')
    def settle(self):
        worker = self.registration.owner._worker
        if worker is not None:
            worker.join(3)
            if worker.is_alive():
                raise RuntimeError('Fake pairing owner did not drain')

    @dbus.service.method('test.pairing')
    def quit(self):
        from gi.repository import GLib
        self.release.set()
        GLib.idle_add(lambda: self.owner.request_stop() or False)


def run_pairing_fixture(ready):
    from gi.repository import GLib
    owner = controller = waiter = None
    with tempfile.TemporaryDirectory(prefix='pairing-native-') as temporary:
        try:
            monitor = PairingMonitor(temporary, [])
            value = options(temporary, os.environ['DBUS_SESSION_BUS_ADDRESS'])
            owner = LocalPairingProcess(value, monitor_factory=monitor.factory)
            owner.start()
            if not owner.ready.wait(8) or owner.failed:
                raise RuntimeError('Pairing-only source owner failed to initialize')
            loop = GLib.MainLoop()
            controller = PairingFixture(owner, monitor, loop, ready)
            waiter = threading.Thread(target=lambda: (owner.done.wait(), GLib.idle_add(lambda: loop.quit() or False)))
            waiter.start()
            ready.send({'owner': owner.publication.bus.get_unique_name()})
            loop.run()
        except BaseException:
            ready.send(traceback.format_exc())
            raise
        finally:
            if controller is not None:
                controller.release.set()
                controller.remove_from_connection()
            if owner is not None:
                owner.request_stop()
                if not owner.done.wait(8):
                    raise RuntimeError('Pairing source owner leaked work')
                if waiter is not None:
                    waiter.join(3)
                owner.join()
                if owner.failed or owner.quarantined or owner.publication._exports:
                    raise RuntimeError('Pairing source cohort did not close cleanly')
            ready.close()
