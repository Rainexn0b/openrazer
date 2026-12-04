# SPDX-License-Identifier: GPL-2.0-or-later

"""Pinned, expected-token sysfs transport. Call only on one owned worker."""

import errno
import re
import threading

from openrazer_daemon.misc.device_identity import DeviceIdentity
from openrazer_daemon.misc.dock_pairing_types import MAX_TOKEN, KernelPairingState, PairingError, parse_kernel_state, positive, valid_serial


class PairingControl:
    def __init__(self, parent, current, io):
        if (not isinstance(parent, DeviceIdentity) or not valid_serial(parent.serial) or not positive(parent.generation)
                or parent.route.parent_serial is not None or parent.route.slot != 0
                or not re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}', parent.route.device_id, re.ASCII)
                or not callable(current) or not all(callable(getattr(io, name, None)) for name in ('read', 'write', 'close'))):
            raise ValueError('Pairing requires an exact registered physical dock and an owned pin')
        self._parent, self._current, self._io = parent, current, io
        self._gate = threading.RLock()
        self._retired = threading.Event()
        self._closed = False
        self._close_error = None

    @property
    def parent(self):
        return self._parent

    def check(self):
        if self._retired.is_set():
            raise PairingError('StaleRegistration')
        try:
            current = self._current(self.parent)
        except BaseException:
            raise PairingError('Unavailable') from None
        if current is not True:
            raise PairingError('StaleRegistration')

    def _state(self):
        self.check()
        try:
            data = self._io.read('pairing_state')
        except OSError as error:
            code = {errno.ENOENT: 'NotSupported', errno.EOPNOTSUPP: 'NotSupported', errno.ESTALE: 'StaleRegistration',
                    errno.EAGAIN: 'NotReady', errno.ENODEV: 'NotReady'}.get(error.errno, 'Unavailable')
            raise PairingError(code) from None
        result = parse_kernel_state(data)
        self.check()
        if result.serial == self.parent.serial:
            raise PairingError('Unavailable')
        return result

    def state(self):
        self.check()
        with self._gate:
            return self._state()

    def _write(self, name, expected, select=False):
        if not isinstance(expected, KernelPairingState):
            raise PairingError('InvalidArgument')
        self.check()
        payload = f'1:{expected.instance}:{expected.scan}' + (':00e8:isolated' if select else '') + '\n'
        try:
            self._io.write(name, payload.encode('ascii'))  # Exactly one unbuffered write; no retry.
            self.check()
            result = self._state()
        except BaseException:
            # A write failure may be a lost ACK or partial dispatch. Never
            # classify it as safe-to-retry, reopen the path or query again.
            raise PairingError('Uncertain') from None
        if result.instance != expected.instance:
            raise PairingError('StaleRegistration')
        return result

    def scan(self, expected):
        self.check()
        with self._gate:
            if not isinstance(expected, KernelPairingState) or expected.phase != 'idle':
                raise PairingError('NotReady')
            if expected.scan >= MAX_TOKEN - 1:
                raise PairingError('Unavailable')
            result = self._write('pairing_scan', expected)
            if result.scan != expected.scan + 1 or result.phase not in ('scanning', 'results'):
                raise PairingError('Uncertain')
            return result

    def poll_scan(self, expected):
        self.check()
        with self._gate:
            if not isinstance(expected, KernelPairingState) or expected.phase != 'scanning':
                raise PairingError('InvalidArgument')
            result = self._state()
            if result.token != expected.token:
                raise PairingError('StaleRegistration')
            if result.phase not in ('scanning', 'results'):
                raise PairingError('Uncertain')
            return result

    def pair(self, expected, pid, isolated):
        self.check()
        with self._gate:
            if (not isinstance(expected, KernelPairingState) or expected.phase != 'results' or expected.candidates != (0xe8,)
                    or type(pid) is not int or pid != 0xe8 or isolated is not True):
                raise PairingError('InvalidArgument')
            result = self._write('pairing_select', expected, select=True)
            if result.token != expected.token:
                raise PairingError('StaleRegistration')
            if result.phase != 'verified':
                raise PairingError('Uncertain')
            return result

    def reconcile(self, expected):
        self.check()
        with self._gate:
            result = self._write('pairing_reconcile', expected)
            if (result.phase == 'idle' and result.scan == expected.scan + 1) or (result.phase == 'verified' and result.scan == expected.scan):
                return result
            raise PairingError('Uncertain')

    def retire(self):
        self._retired.set()

    def close(self):
        self.retire()
        with self._gate:
            if self._close_error is not None:
                raise self._close_error
            if self._closed:
                return
            try:
                self._io.close()  # Query-free; never reopen a reusable pathname.
            except BaseException:
                self._close_error = PairingError('Unavailable')
                raise self._close_error from None
            self._closed = True
