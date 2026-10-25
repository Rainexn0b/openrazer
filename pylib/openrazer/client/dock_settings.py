# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit, generation-bound candidate settings. Never infer support from PID."""

from collections.abc import Mapping
import re
from typing import Any, TypedDict

import dbus as _dbus  # type: ignore


_INTERFACE = 'razer.device.dock.settings'
_SETTINGS = {'mouse_poll_rate', 'mouse_dpi', 'mouse_dpi_stages', 'mouse_scroll_mode', 'mouse_scroll_acceleration',
             'mouse_scroll_smart_reel', 'mouse_matrix_brightness', 'mouse_scroll_led_brightness', 'mouse_logo_led_brightness', 'mouse_lighting'}
_FIELDS = {'schema_version', 'serial', 'generation', 'setting', 'has_requested', 'requested', 'revision',
           'has_observed', 'observed', 'observation_status', 'pending', 'requested_persisted'}


class DockSettingState(TypedDict):
    schema_version: int
    serial: str
    generation: int
    setting: str
    requested: tuple[int, ...] | None
    revision: int | None
    observed: tuple[int, ...] | None
    observation_status: str
    pending: bool
    requested_persisted: bool


def _name(setting: str) -> None:
    if type(setting) is not str or not 1 <= len(setting) <= 64 or setting not in _SETTINGS:
        raise ValueError('Unknown candidate dock setting')


def _valid_vector(setting: str, values: tuple[int, ...]) -> bool:
    if not 1 <= len(values) <= 16 or any(type(value) is not int or not 0 <= value <= 65535 for value in values):
        return False
    if setting == 'mouse_poll_rate':
        return len(values) == 1 and values[0] in (125, 500, 1000, 2000, 4000, 8000)
    if setting == 'mouse_dpi':
        return len(values) == 2 and all(100 <= value <= 50000 for value in values)
    if setting == 'mouse_dpi_stages':
        return (len(values) >= 4 and 1 <= values[1] <= 5 and 1 <= values[0] <= values[1]
                and len(values) == 2 + 2 * values[1] and all(100 <= value <= 50000 for value in values[2:]))
    if setting in ('mouse_scroll_acceleration', 'mouse_scroll_smart_reel'):
        return len(values) == 1 and values[0] in (0, 1)
    if setting == 'mouse_scroll_mode':
        return len(values) == 1 and values[0] in (0, 1, 2)
    if setting != 'mouse_lighting':
        return len(values) == 1 and values[0] <= 255
    if len(values) < 2:
        return False
    zone, effect = values[:2]
    if zone == 3:
        return (effect == 8 and len(values) == 2) or (effect == 9 and len(values) >= 7 and 0 <= values[2] <= values[3] <= 2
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


def parse_setting_state(value: object, serial: str, generation: int, setting: str) -> DockSettingState:
    _name(setting)
    if type(serial) is not str or not re.fullmatch(r'[A-Z0-9]{1,22}', serial, re.ASCII) or type(generation) is not int or not 1 <= generation < (1 << 64):
        raise ValueError('Invalid expected candidate registration')
    if not isinstance(value, Mapping) or len(value) != len(_FIELDS) or set(value) != _FIELDS:
        raise ValueError('Missing or unknown candidate setting fields')

    def number(key: str, wire_type: type, maximum: int) -> int:
        item = value[key]
        if type(item) not in (int, wire_type) or not 0 <= item <= maximum:
            raise ValueError('Invalid candidate setting integer: ' + key)
        return int(item)

    def text(key: str) -> str:
        item = value[key]
        if type(item) not in (str, _dbus.String) or not 1 <= len(item) <= 64:
            raise ValueError('Invalid candidate setting string: ' + key)
        return str(item)

    def flag(key: str) -> bool:
        item = value[key]
        if type(item) not in (bool, _dbus.Boolean):
            raise ValueError('Invalid candidate setting flag: ' + key)
        return bool(item)

    def vector(key: str, present: bool) -> tuple[int, ...] | None:
        items = value[key]
        if (type(items) not in (tuple, list, _dbus.Array) or len(items) > 16
                or (type(items) is _dbus.Array and items.signature != 'q')
                or any(type(item) not in (int, _dbus.UInt16) for item in items)):
            raise ValueError('Invalid candidate setting vector')
        native = tuple(int(item) for item in items)
        if not present:
            if native:
                raise ValueError('Absent candidate setting has values')
            return None
        if not _valid_vector(setting, native):
            raise ValueError('Invalid candidate setting values')
        return native

    requested = flag('has_requested')
    observed = flag('has_observed')
    revision = number('revision', _dbus.UInt64, (1 << 64) - 1)
    result: DockSettingState = {
        'schema_version': number('schema_version', _dbus.UInt32, (1 << 32) - 1), 'serial': text('serial'),
        'generation': number('generation', _dbus.UInt64, (1 << 64) - 1), 'setting': text('setting'),
        'requested': vector('requested', requested), 'revision': revision if requested else None,
        'observed': vector('observed', observed), 'observation_status': text('observation_status'),
        'pending': flag('pending'), 'requested_persisted': flag('requested_persisted'),
    }
    status = result['observation_status']
    if (result['schema_version'] != 1 or result['serial'] != serial or result['generation'] != generation or generation == 0
            or result['setting'] != setting or requested != (revision > 0)
            or status not in ('unknown', 'observed', 'confirmed', 'acknowledged', 'unconfirmed')
            or observed != (status in ('observed', 'confirmed'))
            or (setting == 'mouse_lighting' and observed) or (status == 'acknowledged' and setting != 'mouse_lighting')
            or (not requested and (result['pending'] or result['requested_persisted'] or status in ('confirmed', 'acknowledged')))
            or (requested and not result['pending'] and status not in ('confirmed', 'acknowledged'))
            or (status == 'confirmed' and not result['pending'] and result['observed'] != result['requested'])):
        raise ValueError('Inconsistent candidate setting state or registration')
    return result


class DockSettingsClient:
    """A handle to one bus owner/registration. Recreate after transport changes."""

    def __init__(self, proxy: Any, serial: str, generation: int) -> None:
        if type(serial) is not str or not re.fullmatch(r'[A-Z0-9]{1,22}', serial, re.ASCII) or type(generation) is not int or not 1 <= generation < (1 << 64):
            raise ValueError('Invalid candidate client registration')
        self._interface = _dbus.Interface(proxy, _INTERFACE)
        self._serial, self._generation = serial, generation
        self._checked = False

    @property
    def generation(self) -> int:
        return self._generation

    def _parse(self, value: object, setting: str) -> DockSettingState:
        result = parse_setting_state(value, self._serial, self._generation, setting)
        self._checked = True
        return result

    def read(self, setting: str) -> DockSettingState:
        _name(setting)
        return self._parse(self._interface.readSetting(_dbus.UInt64(self._generation), setting), setting)

    def write(self, setting: str, values: tuple[int, ...]) -> DockSettingState:
        _name(setting)
        if type(values) is not tuple or not _valid_vector(setting, values):
            raise ValueError('Invalid candidate setting request')
        if not self._checked:
            self.state(setting)  # Negotiate the state schema without RF before the first write.
        return self._parse(self._interface.writeSetting(_dbus.UInt64(self._generation), setting, _dbus.Array(values, signature='q')), setting)

    def restore(self, setting: str) -> DockSettingState:
        _name(setting)
        if not self._checked:
            self.state(setting)
        return self._parse(self._interface.restoreSetting(_dbus.UInt64(self._generation), setting), setting)

    def state(self, setting: str) -> DockSettingState:
        _name(setting)
        return self._parse(self._interface.getSettingState(_dbus.UInt64(self._generation), setting), setting)
