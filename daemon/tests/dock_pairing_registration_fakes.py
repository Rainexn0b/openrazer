# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
import queue
import threading
from types import SimpleNamespace

from daemon.tests.dock_pairing_fakes import ScriptIO
from daemon.tests.dock_pairing_topology_fakes import Inventory
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle
from openrazer_daemon.misc.dock_pairing_registration import PairingDockRegistration


class Publication:
    def __init__(self, test, state):
        self.test, self.state = test, state
        self.exports = {}

    def publish(self, service, path):
        self.test.assertFalse(self.state.lock._is_owned())
        self.test.assertNotIn(path, self.exports)
        self.exports[path] = service

    def unpublish(self, service):
        self.test.assertFalse(self.state.lock._is_owned())
        for path, owner in list(self.exports.items()):
            if owner is service:
                del self.exports[path]


class OwnedScriptIO(ScriptIO):
    def __init__(self, test, registration):
        self.original = registration._control._io
        self.registration = registration
        super().__init__(test, self._outside_locks)

    def _outside_locks(self):
        self.test.assertFalse(self.registration.state.lock._is_owned(), 'Pairing I/O under collection lock')
        self.test.assertFalse(self.registration.owner._lock._is_owned(), 'Pairing I/O under owner lock')

    def close(self):
        super().close()
        self.original.close()


class RegisteredDock:
    def __init__(self, test, temporary, *, publication=None):
        self.test = test
        self.inventory = Inventory(temporary)
        self.path = Path(self.inventory.control.sys_path)
        (self.path / 'device_serial').write_bytes(b'DOCK123\n')
        for name in ('pairing_state', 'pairing_scan', 'pairing_select', 'pairing_reconcile'):
            (self.path / name).write_bytes(b'')
        self.state, self.collection = DeviceLifecycle(), DeviceCollection()
        self.publication = publication or Publication(test, self.state)
        self.epoch = self.state.observe(SimpleNamespace(sys_name=self.path.name, sys_path=str(self.path)))
        self.registration = PairingDockRegistration(self.state, self.collection, self.epoch, self.inventory.topology, self.publication)
        self.io = None
        self.callbacks = queue.Queue()

    def execute(self):
        self.registration.execute()
        self.service = self.registration.service
        self.service.replies.idle_add = self.callbacks.put
        self.io = OwnedScriptIO(self.test, self.registration)
        self.registration._control._io = self.io
        return self.registration.identity

    def finish_owner(self, future):
        try:
            return future.result(3)
        finally:
            self.registration.owner._worker.join(3)
            self.test.assertFalse(self.registration.owner._worker.is_alive())

    def rpc(self, name, *args):
        replies, failures = [], []
        getattr(self.service, name)(*args, reply=replies.append, failure=failures.append)
        self.callbacks.get(timeout=3)()
        worker = self.registration.owner._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(3)
            self.test.assertFalse(worker.is_alive())
        self.test.assertEqual(len(replies) + len(failures), 1)
        return replies[0] if replies else failures[0]

    def args(self):
        value = self.registration.owner.snapshot()
        return value.generation, value.operation
