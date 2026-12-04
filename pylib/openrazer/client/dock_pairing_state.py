# SPDX-License-Identifier: GPL-2.0-or-later

"""Strict native pairing wire values, independent from daemon implementation."""

from collections.abc import Mapping
import re
from typing import Any, TypedDict

import dbus as _dbus  # type: ignore


MAX_TOKEN = (1 << 64) - 1
FIELDS = {'schema_version', 'parent_serial', 'generation', 'operation', 'phase', 'busy', 'candidates', 'identity_generation', 'serial'}
PHASES = {'uninitialized', 'refreshing', 'reconciling', 'unavailable', 'idle', 'scanning', 'results', 'pairing', 'verifying', 'verified', 'uncertain'}


class DockPairingState(TypedDict):
    schema_version: int
    parent_serial: str
    generation: int
    operation: int
    phase: str
    busy: bool
    candidates: tuple[int, ...]
    identity_generation: int
    serial: str


def serial_valid(value: object) -> bool:
    return type(value) is str and re.fullmatch(r'[A-Z0-9]{1,22}', value, re.ASCII) is not None


def _number(value: Any, wire_type: type, maximum: int) -> int:
    if type(value) not in (int, wire_type) or not 0 <= value <= maximum:
        raise ValueError('Invalid pairing integer')
    return int(value)


def _text(value: Any, maximum: int = 22) -> str:
    if type(value) not in (str, _dbus.String) or not 0 <= len(value) <= maximum:
        raise ValueError('Invalid pairing text')
    return str(value)


def _flag(value: Any) -> bool:
    if type(value) not in (bool, _dbus.Boolean):
        raise ValueError('Invalid pairing flag')
    return bool(value)


def parse_capabilities(value: object) -> None:
    fields = {'schema_version', 'initial_only', 'candidate_pid', 'requires_isolation', 'scan_interruption_ack', 'cancel_is_local'}
    if not isinstance(value, Mapping) or len(value) != len(fields) or set(value) != fields:
        raise ValueError('Unknown pairing capabilities')
    if _number(value['schema_version'], _dbus.UInt32, (1 << 32) - 1) != 1 or _number(value['candidate_pid'], _dbus.UInt16, 65535) != 0xe8:
        raise ValueError('Unsupported pairing capabilities')
    if not all(_flag(value[name]) for name in fields - {'schema_version', 'candidate_pid'}):
        raise ValueError('Unsupported pairing safety contract')


def parse_pairing_state(value: object, parent_serial: str, generation: int | None = None) -> DockPairingState:
    if not serial_valid(parent_serial) or (generation is not None and (type(generation) is not int or not 1 <= generation < MAX_TOKEN)):
        raise ValueError('Invalid expected pairing registration')
    if not isinstance(value, Mapping) or len(value) != len(FIELDS) or set(value) != FIELDS:
        raise ValueError('Unknown pairing state fields')
    candidates = value['candidates']
    if (type(candidates) not in (tuple, list, _dbus.Array) or len(candidates) > 6
            or (type(candidates) is _dbus.Array and candidates.signature != 'q')):
        raise ValueError('Invalid pairing candidates')
    pids = tuple(_number(pid, _dbus.UInt16, 65534) for pid in candidates)
    if any(pid == 0 for pid in pids):
        raise ValueError('Invalid pairing PID')
    result: DockPairingState = {
        'schema_version': _number(value['schema_version'], _dbus.UInt32, (1 << 32) - 1),
        'parent_serial': _text(value['parent_serial']), 'generation': _number(value['generation'], _dbus.UInt64, MAX_TOKEN - 1),
        'operation': _number(value['operation'], _dbus.UInt64, MAX_TOKEN - 1), 'phase': _text(value['phase']),
        'busy': _flag(value['busy']), 'candidates': pids,
        'identity_generation': _number(value['identity_generation'], _dbus.UInt64, MAX_TOKEN - 1), 'serial': _text(value['serial']),
    }
    if (result['schema_version'] != 1 or result['parent_serial'] != parent_serial or not result['generation']
            or (generation is not None and result['generation'] != generation) or result['phase'] not in PHASES
            or (result['phase'] != 'results' and pids)
            or (result['phase'] in ('refreshing', 'reconciling', 'scanning', 'pairing', 'verifying') and not result['busy'])):
        raise ValueError('Inconsistent pairing state or registration')
    if result['phase'] == 'verified':
        if not result['identity_generation'] or not serial_valid(result['serial']) or result['serial'] == parent_serial:
            raise ValueError('Unverified pairing identity')
    elif result['identity_generation'] or result['serial']:
        raise ValueError('Pairing identity outside verified state')
    return result
