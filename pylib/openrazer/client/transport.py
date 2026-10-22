# SPDX-License-Identifier: GPL-2.0-or-later

"""Strict version-1 Naga transport metadata; no display-name inference."""

from collections.abc import Mapping
import re
from typing import TypedDict

import dbus as _dbus  # type: ignore


class TransportInfo(TypedDict):
    schema_version: int
    transport: str
    physical_vid: int
    physical_pid: int
    device_vid: int
    device_pid: int
    serial: str
    parent_serial: str
    slot: int
    generation: int
    device_mode_control: bool
    remapping_supported: bool


def parse_transport_info(value: object, serial: str, physical_ids: tuple[int, int]) -> TransportInfo:
    if not isinstance(value, Mapping) or set(value) != set(TransportInfo.__annotations__):
        raise ValueError('Missing or unknown transport metadata fields')

    def number(key: str, wire_type: type, maximum: int) -> int:
        item = value[key]
        if type(item) not in (int, wire_type) or not 0 <= item <= maximum:
            raise ValueError('Invalid transport metadata integer: ' + key)
        return int(item)

    def text(key: str) -> str:
        item = value[key]
        if type(item) not in (str, _dbus.String):
            raise ValueError('Invalid transport metadata string: ' + key)
        return str(item)

    def flag(key: str) -> bool:
        item = value[key]
        if type(item) not in (bool, _dbus.Boolean):
            raise ValueError('Invalid transport metadata flag: ' + key)
        return bool(item)

    info: TransportInfo = {
        'schema_version': number('schema_version', _dbus.UInt32, (1 << 32) - 1), 'transport': text('transport'),
        'physical_vid': number('physical_vid', _dbus.UInt16, 65535), 'physical_pid': number('physical_pid', _dbus.UInt16, 65535),
        'device_vid': number('device_vid', _dbus.UInt16, 65535), 'device_pid': number('device_pid', _dbus.UInt16, 65535),
        'serial': text('serial'), 'parent_serial': text('parent_serial'), 'slot': number('slot', _dbus.Byte, 255),
        'generation': number('generation', _dbus.UInt64, (1 << 64) - 1),
        'device_mode_control': flag('device_mode_control'), 'remapping_supported': flag('remapping_supported'),
    }
    if (info['schema_version'] != 1 or info['serial'] != serial or not re.fullmatch(r'[A-Z0-9]{1,22}', info['serial'], re.ASCII)
            or info['generation'] == 0 or info['physical_vid'] != 0x1532 or info['device_vid'] != 0x1532
            or (info['physical_vid'], info['physical_pid']) != physical_ids):
        raise ValueError('Unsupported or inconsistent transport identity')
    if info['transport'] == 'mouse_dock_pro':
        valid = (info['physical_pid'] == 0x00A4 and info['device_pid'] == 0x00E8 and info['slot'] == 1
                 and bool(re.fullmatch(r'[A-Z0-9]{1,22}', info['parent_serial'], re.ASCII)) and info['parent_serial'] != serial
                 and not info['device_mode_control'] and not info['remapping_supported'])
    else:
        pid = {'wired': 0x00E7, 'hyperspeed': 0x00E8}.get(info['transport'])
        valid = (pid is not None and info['physical_pid'] == pid and info['device_pid'] == pid and info['slot'] == 0
                 and info['parent_serial'] == '' and info['device_mode_control'] and info['remapping_supported'])
    if not valid:
        raise ValueError('Unsupported or inconsistent Naga route')
    return info
