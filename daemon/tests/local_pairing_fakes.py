# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
from types import SimpleNamespace

from daemon.tests.dock_pairing_fakes import IDLE
from daemon.tests.dock_pairing_topology_fakes import Inventory


class PairingMonitor:
    def __init__(self, root, trace):
        self.inventory = Inventory(root)
        self.context = self.inventory.context
        path = Path(self.inventory.control.sys_path)
        (path / 'device_serial').write_bytes(b'DOCK123\n')
        (path / 'pairing_state').write_bytes(IDLE)
        for name in ('pairing_scan', 'pairing_select', 'pairing_reconcile'):
            (path / name).write_bytes(b'')
        self.trace = trace
        self.retired = self.closed = False
        self.changed = self.failed = None

    def factory(self, changed, failed):
        self.changed, self.failed = changed, failed
        return self

    def open(self):
        self.trace.append('monitor-open')

    def start(self):
        self.trace.append('monitor-start')

    def retire(self):
        self.retired = True

    def close(self):
        self.trace.append('monitor-close')
        self.closed = True


def options(root, address='unix:path=/fake-pairing-bus'):
    path = Path(root) / 'pairing.conf'
    path.write_text('[Startup]\n')
    path.chmod(0o600)
    return SimpleNamespace(config_path=str(path), address=address, preflight=lambda: None)
