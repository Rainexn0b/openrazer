# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit candidate dock sessions; no discovery loop, retries or publication.

Callers must dispatch all methods that touch sysfs to a worker, outside collection
locks and the D-Bus dispatch thread. Parent/child predicates perform bookkeeping
only, taking the collection lock briefly if needed. They must check exact records,
not just serial equality. Constructing or retiring these objects does no I/O.
Retire under the collection lock if needed; call close/drain outside that lock.
"""

import errno
import os
import re
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from openrazer_daemon.misc.device_identity import DeviceIdentity


_U64_MAX = (1 << 64) - 1
_SERIAL = re.compile(r'[A-Z0-9]{1,22}', re.ASCII)
_HEADER = re.compile(rb'1:([1-9][0-9]{0,19}):([1-9][0-9]{0,19}):1:00e8:([A-Z0-9]{1,22})', re.ASCII)
_PARENT_ID = re.compile(r'0003:1532:00A4\.[0-9A-F]{4}', re.ASCII)
_MAX_TEXT = 256


class DockDisconnectedError(OSError):
    """Explicit passive link-down. A raw errno alone must not retire a child."""

    def __init__(self):
        super().__init__(errno.ENOTCONN, 'Dock reports mouse link down')


def _stale():
    return OSError(errno.ESTALE, 'Dock parent, child or kernel route changed')


def _protocol():
    return OSError(errno.EPROTO, 'Invalid versioned dock sysfs response')


@dataclass(frozen=True)
class DockTarget:
    instance: int
    generation: int
    serial: str

    def __post_init__(self):
        if (type(self.instance) is not int or not 1 <= self.instance <= _U64_MAX
                or type(self.generation) is not int or not 1 <= self.generation <= _U64_MAX
                or type(self.serial) is not str or not _SERIAL.fullmatch(self.serial)):
            raise ValueError('Invalid kernel dock identity')

    def header(self):
        return f'1:{self.instance}:{self.generation}:1:00e8:{self.serial}'.encode('ascii')


class DockSetting(Enum):
    POLL_RATE = 'mouse_poll_rate'
    DPI = 'mouse_dpi'
    DPI_STAGES = 'mouse_dpi_stages'
    SCROLL_MODE = 'mouse_scroll_mode'
    SCROLL_ACCELERATION = 'mouse_scroll_acceleration'
    SCROLL_SMART_REEL = 'mouse_scroll_smart_reel'
    THUMB_BRIGHTNESS = 'mouse_matrix_brightness'
    WHEEL_BRIGHTNESS = 'mouse_scroll_led_brightness'
    LOGO_BRIGHTNESS = 'mouse_logo_led_brightness'
    LIGHTING = 'mouse_lighting'


def validate_values(setting, values):
    """Reject coercion, clamp/default semantics and malformed complete vectors."""
    if (not isinstance(setting, DockSetting) or type(values) is not tuple or not 1 <= len(values) <= 16
            or any(type(value) is not int or not 0 <= value <= 65535 for value in values)):
        raise ValueError('Invalid dock setting vector')
    if setting is DockSetting.POLL_RATE:
        valid = len(values) == 1 and values[0] in (125, 500, 1000, 2000, 4000, 8000)
    elif setting is DockSetting.DPI:
        valid = len(values) == 2 and all(100 <= value <= 50000 for value in values)
    elif setting is DockSetting.DPI_STAGES:
        valid = (len(values) >= 4 and 1 <= values[1] <= 5 and 1 <= values[0] <= values[1]
                 and len(values) == 2 + 2 * values[1] and all(100 <= value <= 50000 for value in values[2:]))
    elif setting in (DockSetting.SCROLL_ACCELERATION, DockSetting.SCROLL_SMART_REEL):
        valid = len(values) == 1 and values[0] in (0, 1)
    elif setting is DockSetting.SCROLL_MODE:
        valid = len(values) == 1 and values[0] in (0, 1, 2)
    elif setting is DockSetting.LIGHTING:
        valid = _lighting_valid(values)
    else:
        valid = len(values) == 1 and values[0] <= 255
    if not valid:
        raise ValueError('Unsupported or out-of-range dock setting vector')


def _lighting_valid(values):
    if len(values) < 2:
        return False
    zone, effect = values[:2]
    if zone == 3:
        if effect == 8:
            return len(values) == 2
        return (effect == 9 and len(values) >= 7 and 0 <= values[2] <= values[3] <= 2
                and len(values) == 4 + 3 * (values[3] - values[2] + 1) and all(value <= 255 for value in values[4:]))
    if zone not in (0, 1, 2):
        return False
    if effect in (0, 2, 3):
        return len(values) == 2
    if effect in (1, 4, 5):
        return len(values) == (8 if effect == 5 else 5) and all(value <= 255 for value in values[2:])
    if effect == 6:
        return len(values) == 6 and 1 <= values[2] <= 4 and all(value <= 255 for value in values[3:])
    return effect == 7 and zone in (1, 2) and len(values) == 3 and values[2] in (1, 2)


def parse_response(data, setting=None):
    """Kernel reads require one LF, exact canonical fields and bounded integers."""
    if type(data) is not bytes or not 1 <= len(data) < _MAX_TEXT or not data.endswith(b'\n'):
        raise _protocol()
    parts = data[:-1].split(b':')
    match = _HEADER.fullmatch(b':'.join(parts[:6]))
    if match is None:
        raise _protocol()
    try:
        target = DockTarget(int(match[1]), int(match[2]), match[3].decode('ascii'))
        if setting is None:
            if len(parts) != 6:
                raise ValueError('Unexpected identity values')
            return target, ()
        values = []
        for part in parts[6:]:
            if not re.fullmatch(rb'0|[1-9][0-9]{0,4}', part, re.ASCII):
                raise ValueError('Noncanonical value')
            values.append(int(part))
        values = tuple(values)
        validate_values(setting, values)
        return target, values
    except ValueError as err:
        raise _protocol() from err


def parse_dpi_observation(data):
    """One atomic passive identity/sequence/vector; never use the legacy cache."""
    if type(data) is not bytes or not 1 <= len(data) < _MAX_TEXT or not data.endswith(b'\n'):
        raise _protocol()
    parts = data[:-1].split(b':')
    if len(parts) != 9 or not re.fullmatch(rb'[1-9][0-9]{0,19}', parts[6], re.ASCII):
        raise _protocol()
    sequence = int(parts[6])
    if sequence > _U64_MAX:
        raise _protocol()
    target, values = parse_response(b':'.join(parts[:6] + parts[7:]) + b'\n', DockSetting.DPI)
    return target, sequence, values


class _Sysfs:
    def __init__(self, path, serial, *, directory=None):
        self.path = Path(path)
        self.serial = serial
        self._directory = directory  # An optional already-owned, verified pin.

    @staticmethod
    def _file(directory, name, mode):
        flags = os.O_RDONLY if mode == 'rb' else os.O_WRONLY | os.O_TRUNC
        descriptor = os.open(name, flags | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=directory)
        try:
            return os.fdopen(descriptor, mode, buffering=0)
        except BaseException:
            os.close(descriptor)
            raise

    def _root(self):
        if self._directory is None:
            # Follow the normal /sys/bus/hid/devices symlink once, then pin the
            # directory inode. A reused pathname must never redirect this route.
            directory = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                with self._file(directory, 'device_serial', 'rb') as stream:
                    if stream.read(24) != self.serial.encode('ascii') + b'\n':
                        raise _stale()
            except BaseException:
                os.close(directory)
                raise
            self._directory = directory
        return self._directory

    def read(self, name):
        with self._file(self._root(), name, 'rb') as stream:
            return stream.read(_MAX_TEXT)

    def write(self, name, payload):
        # One unbuffered write, never a userspace short-write retry. A failed
        # write/close is an unconfirmed physical outcome, not persisted success.
        with self._file(self._root(), name, 'wb') as stream:
            if stream.write(payload) != len(payload):
                raise OSError(errno.EIO, 'Short dock sysfs write')

    def close(self):
        directory, self._directory = self._directory, None
        if directory is not None:
            os.close(directory)


class DockControl:
    """One trusted registered physical 1532:00a4 parent and its I/O gate.

    This is not a physical-discovery heuristic. The future lifecycle adapter must
    supply the exact registered parent's control-interface path and predicate.
    Neither an arbitrary saved PID/serial nor this object authorizes publication.
    """

    def __init__(self, path, parent, parent_current, *, io=None):
        if (not isinstance(parent, DeviceIdentity) or parent.route.parent_serial is not None
                or not _PARENT_ID.fullmatch(parent.route.device_id) or type(parent.serial) is not str or not _SERIAL.fullmatch(parent.serial)
                or type(parent.generation) is not int or not 1 <= parent.generation <= _U64_MAX
                or Path(path).name != parent.route.device_id or not callable(parent_current)):
            raise ValueError('A dock session needs an exact registered physical parent')
        self._parent = parent
        self._parent_current = parent_current
        self._io = _Sysfs(path, parent.serial) if io is None else io
        self._retired = threading.Event()
        self._gate = threading.RLock()

    @property
    def parent(self):
        return self._parent

    def check(self):
        if self._retired.is_set() or not self._parent_current(self.parent):
            raise _stale()

    def _read(self, name, check):
        check()
        data = self._io.read(name)
        check()
        return data

    def _up(self, check):
        data = self._read('mouse_connected', check)
        if type(data) is not bytes:
            raise _protocol()
        if data == b'0\n':
            raise DockDisconnectedError()
        if data != b'1\n':
            raise _protocol()

    def discover(self):
        self.check()
        with self._gate:
            self._up(self.check)
            target, _ = parse_response(self._read('mouse_identity', self.check))
            if target.serial == self.parent.serial:
                raise _protocol()
            self._up(self.check)
            return target

    def bind(self, target, child_current):
        if not isinstance(target, DockTarget) or target.serial == self.parent.serial or not callable(child_current):
            raise ValueError('A child needs a verified kernel target and lifetime guard')
        self.check()
        return DockMouseSession(self, target, child_current)

    def retire(self):
        self._retired.set()

    def close(self):
        self.retire()
        with self._gate:
            close = getattr(self._io, 'close', None)
            if close is not None:
                close()  # Drain/release the directory pin, never query hardware.


class DockMouseSession:
    """Identity-bound explicit settings; no monitor, implicit restore or retries."""

    def __init__(self, control, target, child_current):
        self._control = control
        self._target = target
        self._child_current = child_current
        self._retired = threading.Event()

    @property
    def control(self):
        return self._control

    @property
    def target(self):
        return self._target

    def check(self):
        self.control.check()
        if self._retired.is_set() or not self._child_current(self):
            raise _stale()

    def read(self, setting):
        if not isinstance(setting, DockSetting):
            raise ValueError('Unknown dock setting')
        if setting is DockSetting.LIGHTING:
            raise OSError(errno.EOPNOTSUPP, 'Lighting has no validated visual-state readback')
        self.check()
        with self.control._gate:
            self.control._up(self.check)
            target, values = parse_response(self.control._read(setting.value, self.check), setting)
            if target != self.target:
                raise _stale()
            self.control._up(self.check)
            return values

    def write(self, setting, values):
        validate_values(setting, values)
        payload = self.target.header() + b':' + b':'.join(str(value).encode('ascii') for value in values) + b'\n'
        self.check()
        with self.control._gate:
            self.control._up(self.check)
            self.check()
            self.control._io.write(setting.value, payload)
            self.check()
            self.control._up(self.check)
        # Non-lighting readback is enforced by the kernel write handler. Do not
        # add a second userspace query/rewrite. Lighting confirms ACKs only.

    def dpi_observation(self):
        """Cached-only read, with the same exact parent/child and pinned directory."""
        self.check()
        with self.control._gate:
            self.control._up(self.check)
            target, sequence, values = parse_dpi_observation(self.control._read('mouse_dpi_observation', self.check))
            if target != self.target:
                raise _stale()
            self.control._up(self.check)
            return sequence, values

    def retire(self):
        self._retired.set()

    def close(self):
        self.retire()
        with self.control._gate:
            pass
