# SPDX-License-Identifier: GPL-2.0-or-later

"""Initial-pairing values. Model discovery is not unique mouse identity."""

from dataclasses import dataclass, field
import errno
import re


PHASES = ('idle', 'scanning', 'results', 'pairing', 'verifying', 'verified', 'uncertain')
MAX_TOKEN = (1 << 64) - 1


class PairingError(OSError):
    def __init__(self, code):
        numbers = {'InvalidArgument': errno.EINVAL, 'Busy': errno.EBUSY, 'StaleRegistration': errno.ESTALE,
                   'NotReady': errno.EAGAIN, 'NotSupported': errno.EOPNOTSUPP, 'Unavailable': errno.EIO,
                   'Uncertain': errno.EIO, 'Conflict': errno.EBUSY}
        if code not in numbers:
            raise ValueError('Unknown pairing error category')
        self.code = code
        super().__init__(numbers[code], 'Dock pairing: ' + code)


def positive(value):
    return type(value) is int and 1 <= value < MAX_TOKEN


def valid_serial(value):
    return type(value) is str and re.fullmatch(r'[A-Z0-9]{1,22}', value, re.ASCII) is not None


@dataclass(frozen=True)
class KernelPairingState:
    instance: int
    scan: int
    phase: str
    candidates: tuple = ()
    identity_generation: int = 0
    serial: str = field(default='', repr=False)

    def __post_init__(self):
        if (not positive(self.instance) or not positive(self.scan) or type(self.phase) is not str or self.phase not in PHASES
                or type(self.candidates) is not tuple or len(self.candidates) > 6
                or any(type(pid) is not int or not 1 <= pid < 65535 for pid in self.candidates)
                or (self.phase != 'results' and self.candidates)):
            raise PairingError('Unavailable')
        if self.phase == 'verified':
            if not positive(self.identity_generation) or not valid_serial(self.serial):
                raise PairingError('Unavailable')
        elif type(self.identity_generation) is not int or self.identity_generation != 0 or self.serial != '' or type(self.serial) is not str:
            raise PairingError('Unavailable')

    @property
    def token(self):
        return self.instance, self.scan


def parse_kernel_state(data):
    if type(data) is not bytes or not 1 <= len(data) <= 256 or not data.endswith(b'\n'):
        raise PairingError('Unavailable')
    parts = data[:-1].split(b':')
    if len(parts) < 7 or parts[0] != b'1' or parts[3] not in tuple(str(i).encode() for i in range(7)) or parts[4] not in tuple(str(i).encode() for i in range(7)):
        raise PairingError('Unavailable')
    count = int(parts[4])
    if len(parts) != 7 + count:
        raise PairingError('Unavailable')

    def number(text, zero=False):
        if (not re.fullmatch(rb'(?:0|[1-9][0-9]{0,19})' if zero else rb'[1-9][0-9]{0,19}', text, re.ASCII)
                or int(text) >= MAX_TOKEN):
            raise PairingError('Unavailable')
        return int(text)

    candidates = parts[5:5 + count]
    if any(not re.fullmatch(rb'[0-9a-f]{4}', pid, re.ASCII) for pid in candidates):
        raise PairingError('Unavailable')
    try:
        serial = parts[-1].decode('ascii')
    except UnicodeError:
        raise PairingError('Unavailable') from None
    if serial != '-' and not valid_serial(serial):
        raise PairingError('Unavailable')
    return KernelPairingState(number(parts[1]), number(parts[2]), PHASES[int(parts[3])], tuple(int(pid, 16) for pid in candidates),
                              number(parts[-2], zero=True), '' if serial == '-' else serial)


@dataclass(frozen=True)
class PairingSnapshot:
    generation: int
    operation: int = 0
    phase: str = 'uninitialized'
    busy: bool = False
    candidates: tuple = ()
    identity_generation: int = 0
    serial: str = field(default='', repr=False)

    def __post_init__(self):
        if (not positive(self.generation) or type(self.operation) is not int or not 0 <= self.operation < MAX_TOKEN
                or type(self.busy) is not bool or type(self.phase) is not str):
            raise PairingError('Unavailable')
        if self.phase in PHASES:
            KernelPairingState(1, 1, self.phase, self.candidates, self.identity_generation, self.serial)
        elif self.phase not in ('uninitialized', 'refreshing', 'reconciling', 'unavailable'):
            raise PairingError('Unavailable')
        elif type(self.candidates) is not tuple or self.candidates or type(self.identity_generation) is not int or self.identity_generation or type(self.serial) is not str or self.serial:
            raise PairingError('Unavailable')
