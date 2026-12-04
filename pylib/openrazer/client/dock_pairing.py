# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit blocking native client; use off GUI/input threads. No auto retries.

Only accept a proxy requested by unique name, with introspect=False at creation.
Negotiation and snapshots are passive. No ordinary DeviceManager startup enrolls
pairing, and this handle never follows a replacement bus owner or registration.
"""

import re
from typing import Any
from xml.etree import ElementTree

import dbus as _dbus  # type: ignore

from openrazer.client.dock_pairing_state import MAX_TOKEN, DockPairingState, parse_capabilities, parse_pairing_state, serial_valid


INTERFACE = 'razer.device.dock.pairing'
METHODS = {'getPairingCapabilities': ('', 'a{sv}'), 'getPairingState': ('', 'a{sv}'),
           'refreshPairing': ('tt', 'a{sv}'), 'scanNearby': ('ttb', 'a{sv}'), 'pairNearby': ('ttqb', 'a{sv}'),
           'reconcilePairing': ('tt', 'a{sv}'), 'cancelPairing': ('tt', 'a{sv}')}


def validate_introspection(value: object) -> None:
    if type(value) not in (str, _dbus.String):
        raise ValueError('Invalid pairing introspection')
    text = str(value)
    if not 1 <= len(text) <= 32768 or '<!ENTITY' in text:
        raise ValueError('Invalid pairing introspection')
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise ValueError('Invalid pairing introspection') from None
    interfaces = [node for node in root.findall('interface') if node.get('name') == INTERFACE]
    if root.tag != 'node' or len(interfaces) != 1:
        raise ValueError('Pairing interface is unavailable')
    observed = {}
    for method in interfaces[0].findall('method'):
        name = method.get('name')
        if name in observed or name not in METHODS:
            raise ValueError('Unknown pairing method contract')
        args = list(method.findall('arg'))
        if any(arg.get('direction') not in ('in', 'out') or arg.get('type') is None for arg in args):
            raise ValueError('Invalid pairing method contract')
        observed[name] = tuple(''.join(arg.get('type', '') for arg in args if arg.get('direction') == direction) for direction in ('in', 'out'))
    if observed != METHODS:
        raise ValueError('Incomplete pairing method contract')


class DockPairingClient:
    def __init__(self, proxy: Any, parent_serial: str, *, timeout: float = 45.0) -> None:
        owner = getattr(proxy, 'bus_name', None)
        if (not serial_valid(parent_serial) or type(owner) is not str or not re.fullmatch(r':[0-9]+\.[0-9]+', owner, re.ASCII)
                or getattr(proxy, 'requested_bus_name', None) != owner
                or getattr(proxy, 'object_path', None) != '/org/razer/device/' + parent_serial):
            raise ValueError('Pairing needs an explicitly unique-owner physical dock proxy')
        if type(timeout) not in (int, float) or not 0.1 <= timeout <= 120:
            raise ValueError('Pairing requires a bounded native RPC timeout')
        self._proxy, self._owner, self._serial = proxy, owner, parent_serial
        self._timeout = float(timeout)
        self._interface = _dbus.Interface(proxy, INTERFACE)
        self._introspection = _dbus.Interface(proxy, 'org.freedesktop.DBus.Introspectable')
        self._generation: int | None = None
        self._checked = False
        self._operation = 0

    def _pinned(self) -> None:
        if (self._proxy.bus_name != self._owner or self._proxy.requested_bus_name != self._owner
                or self._proxy.object_path != '/org/razer/device/' + self._serial):
            self._checked = False
            raise ValueError('Pairing owner or path was replaced')

    def _parse(self, value: object, expected_operation: int | None = None) -> DockPairingState:
        try:
            result = parse_pairing_state(value, self._serial, self._generation)
            if result['operation'] < self._operation or (expected_operation is not None and result['operation'] != expected_operation):
                raise ValueError('Stale or inconsistent pairing operation')
        except ValueError:
            self._checked = False
            raise
        self._operation = result['operation']
        return result

    def negotiate(self) -> DockPairingState:
        self._pinned()
        self._checked = False
        validate_introspection(self._introspection.Introspect(timeout=self._timeout))
        parse_capabilities(self._interface.getPairingCapabilities(timeout=self._timeout))
        result = self._parse(self._interface.getPairingState(timeout=self._timeout))
        self._generation = result['generation']
        self._checked = True
        return result

    def state(self) -> DockPairingState:
        self._pinned()
        if not self._checked:
            raise ValueError('Negotiate pairing capabilities first')
        return self._parse(self._interface.getPairingState(timeout=self._timeout))

    def _request(self, name: str, operation: int, *args: Any) -> DockPairingState:
        self._pinned()
        if not self._checked or self._generation is None:
            raise ValueError('Negotiate pairing capabilities first')
        limit = MAX_TOKEN if name == 'cancelPairing' else MAX_TOKEN - 1
        if type(operation) is not int or not 0 <= operation < limit:
            raise ValueError('Invalid expected pairing operation')
        result = getattr(self._interface, name)(_dbus.UInt64(self._generation), _dbus.UInt64(operation), *args, timeout=self._timeout)
        return self._parse(result, operation if name == 'cancelPairing' else operation + 1)

    def refresh(self, operation: int) -> DockPairingState:
        return self._request('refreshPairing', operation)

    def scan(self, operation: int, interruption_ack: bool) -> DockPairingState:
        if interruption_ack is not True:
            raise ValueError('Explicit scan interruption acknowledgement is required')
        return self._request('scanNearby', operation, _dbus.Boolean(True))

    def pair(self, operation: int, pid: int, isolated: bool) -> DockPairingState:
        if type(pid) is not int or pid != 0xe8 or isolated is not True:
            raise ValueError('Pairing requires Naga selection and explicit isolation acknowledgement')
        return self._request('pairNearby', operation, _dbus.UInt16(pid), _dbus.Boolean(True))

    def reconcile(self, operation: int) -> DockPairingState:
        return self._request('reconcilePairing', operation)

    def cancel(self, operation: int) -> DockPairingState:
        return self._request('cancelPairing', operation)
