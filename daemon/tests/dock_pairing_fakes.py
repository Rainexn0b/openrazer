# SPDX-License-Identifier: GPL-2.0-or-later

"""Scripted pairing boundary; no path discovery, real files, USB or device nodes."""

from collections import deque
from contextlib import contextmanager
import threading
from unittest.mock import Mock

from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.dock_pairing import DockPairing
from openrazer_daemon.misc.dock_pairing_transport import PairingControl


PARENT = '0003:1532:00A4.0001'
IDLE = b'1:17:23:0:0:0:-\n'
SCANNING = b'1:17:24:1:0:0:-\n'
RESULTS = b'1:17:24:2:1:00e8:0:-\n'
VERIFIED = b'1:17:24:5:0:31:NAGA123\n'
UNCERTAIN = b'1:17:24:6:0:0:-\n'


class ScriptIO:
    def __init__(self, test, unlocked=lambda: None):
        self.test, self.unlocked = test, unlocked
        self.script, self.calls = deque(), []
        self.closes = 0
        self.close_error = None

    def step(self, operation, name, result):
        self.script.append((operation, name, result))

    def run(self, operation, name, payload=None):
        self.unlocked()
        self.calls.append((operation, name, payload))
        self.test.assertTrue(self.script, 'Unexpected pairing I/O')
        expected_operation, expected_name, result = self.script.popleft()
        self.test.assertEqual((operation, name), (expected_operation, expected_name))
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return result(payload)
        if operation == 'write':
            self.test.assertEqual(payload, result)
            return None
        return result

    def read(self, name):
        return self.run('read', name)

    def write(self, name, payload):
        return self.run('write', name, payload)

    def close(self):
        self.unlocked()
        self.closes += 1
        if self.close_error is not None:
            raise self.close_error


class Harness:
    def __init__(self, test, **kwargs):
        self.test = test
        self.collection_lock = threading.RLock()
        self.collection = DeviceCollection()
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.parent = self.collection[PARENT].identity
        self.owner = None
        self.active = self.topology_calls = 0
        self.topology = lambda: True
        self.io = ScriptIO(test, self.unlocked)
        self.control = PairingControl(self.parent, self.current, self.io)
        self.owner = DockPairing(self.control, self.operation, self.safe_topology, **kwargs)

    def unlocked(self):
        self.test.assertFalse(self.collection_lock._is_owned(), 'Collection lock across pairing I/O')
        self.test.assertFalse(self.owner._lock._is_owned(), 'Owner lock across external callback')

    def current(self, identity):
        if self.owner is not None:
            self.test.assertFalse(self.owner._lock._is_owned(), 'Owner -> collection lock inversion')
        with self.collection_lock:
            return self.collection.is_current(identity)

    @contextmanager
    def operation(self):
        self.unlocked()
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1

    def safe_topology(self):
        self.unlocked()
        self.test.assertEqual(self.active, 1)
        self.topology_calls += 1
        return self.topology()

    def request(self, name, *args):
        state = self.owner.snapshot()
        return getattr(self.owner, name)(state.generation, state.operation, *args)

    def finish(self, future):
        try:
            return future.result(3)
        finally:
            self.owner._worker.join(3)
            self.test.assertFalse(self.owner._worker.is_alive(), 'Pairing worker leaked')

    def refresh(self, state=IDLE):
        self.io.step('read', 'pairing_state', state)
        return self.finish(self.request('refresh'))

    def scan_script(self, result=RESULTS):
        self.io.step('write', 'pairing_scan', b'1:17:23\n')
        self.io.step('read', 'pairing_state', result)

    def results(self):
        self.refresh()
        self.scan_script()
        return self.finish(self.request('scan', True))


def barrier():
    entered, release = threading.Event(), threading.Event()

    def hold(_payload=None):
        entered.set()
        if not release.wait(4):
            raise AssertionError('Missing fake pairing barrier release')

    return entered, release, hold
