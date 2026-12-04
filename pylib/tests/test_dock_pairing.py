# SPDX-License-Identifier: GPL-2.0-or-later

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dbus

from openrazer.client.dock_pairing import DockPairingClient, INTERFACE, validate_introspection
from openrazer.client.dock_pairing_state import parse_capabilities, parse_pairing_state


def xml():
    inputs = {'getPairingCapabilities': '', 'getPairingState': '', 'refreshPairing': 'tt', 'scanNearby': 'ttb',
              'pairNearby': 'ttqb', 'reconcilePairing': 'tt', 'cancelPairing': 'tt'}
    return '<node><interface name="razer.device.dock.pairing">' + ''.join(
        '<method name="' + name + '">' + ''.join('<arg type="' + kind + '" direction="in"/>' for kind in signature)
        + '<arg type="a{sv}" direction="out"/></method>' for name, signature in inputs.items()) + '</interface></node>'


def state(**changes):
    result = {'schema_version': 1, 'parent_serial': 'DOCK123', 'generation': 11, 'operation': 0,
              'phase': 'uninitialized', 'busy': False, 'candidates': (), 'identity_generation': 0, 'serial': ''}
    return {**result, **changes}


CAPABILITIES = {'schema_version': 1, 'initial_only': True, 'candidate_pid': 0xe8,
                'requires_isolation': True, 'scan_interruption_ack': True, 'cancel_is_local': True}


class DockPairingClientTest(unittest.TestCase):
    def setUp(self):
        self.proxy = SimpleNamespace(bus_name=':1.9', requested_bus_name=':1.9', object_path='/org/razer/device/DOCK123')
        self.api, self.introspection = Mock(), Mock()
        self.introspection.Introspect.return_value = xml()
        self.api.getPairingCapabilities.return_value = CAPABILITIES
        self.api.getPairingState.return_value = state()
        self.patcher = patch('openrazer.client.dock_pairing._dbus.Interface', side_effect=lambda _proxy, name: self.api if name == INTERFACE else self.introspection)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.client = DockPairingClient(self.proxy, 'DOCK123')

    def test_constructor_and_unnegotiated_actions_never_contact_remote(self):
        self.api.assert_not_called()
        self.introspection.assert_not_called()
        with self.assertRaises(ValueError):
            self.client.scan(0, True)
        with self.assertRaises(ValueError):
            self.client.state()
        self.assertEqual(self.api.mock_calls, [])

    def test_only_explicit_unique_name_and_physical_path_are_accepted(self):
        for changes in ({'bus_name': 'org.razer'}, {'requested_bus_name': 'org.razer'}, {'object_path': '/org/razer/device/OTHER'}):
            proxy = SimpleNamespace(**{**vars(self.proxy), **changes})
            with self.assertRaises(ValueError):
                DockPairingClient(proxy, 'DOCK123')
        for timeout in (True, 0, -1, 121, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                DockPairingClient(self.proxy, 'DOCK123', timeout=timeout)

    def test_negotiate_validates_introspection_capabilities_and_initial_generation(self):
        observed = self.client.negotiate()
        self.assertEqual(observed, state())
        self.introspection.Introspect.assert_called_once_with(timeout=45.0)
        self.api.getPairingCapabilities.assert_called_once_with(timeout=45.0)
        self.api.getPairingState.assert_called_once_with(timeout=45.0)
        self.assertFalse(self.api.scanNearby.called or self.api.pairNearby.called)

    def test_expected_operation_and_native_types_are_transmitted_once(self):
        self.client.negotiate()
        for method, args, native, operation in (
                ('refresh', (), 'refreshPairing', 1), ('scan', (True,), 'scanNearby', 2),
                ('pair', (0xe8, True), 'pairNearby', 3), ('reconcile', (), 'reconcilePairing', 4), ('cancel', (), 'cancelPairing', 4)):
            getattr(self.api, native).return_value = state(operation=operation, phase='uncertain')
            previous = operation if method == 'cancel' else operation - 1
            getattr(self.client, method)(previous, *args)
            call = getattr(self.api, native).call_args
            self.assertEqual(tuple(int(value) for value in call.args[:2]), (11, previous))
            self.assertIs(type(call.args[0]), dbus.UInt64)
            self.assertIs(type(call.args[1]), dbus.UInt64)
            getattr(self.api, native).assert_called_once()
        self.assertIs(type(self.api.scanNearby.call_args.args[2]), dbus.Boolean)
        self.assertIs(type(self.api.pairNearby.call_args.args[2]), dbus.UInt16)
        self.assertIs(type(self.api.pairNearby.call_args.args[3]), dbus.Boolean)
        terminal = (1 << 64) - 2
        self.api.cancelPairing.return_value = state(operation=terminal, phase='uncertain')
        self.assertEqual(self.client.cancel(terminal)['operation'], terminal)
        with self.assertRaises(ValueError):
            self.client.refresh(terminal)

    def test_invalid_arguments_reject_before_remote_mutation(self):
        self.client.negotiate()
        for action, args in (('scan', (0, False)), ('scan', (0, 1)), ('pair', (0, 0xab, True)), ('pair', (0, True, True)),
                             ('pair', (0, 0xe8, 1)), ('refresh', (True,)), ('refresh', (-1,)), ('cancel', ((1 << 64),))):
            with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                getattr(self.client, action)(*args)
        self.assertFalse(self.api.scanNearby.called or self.api.pairNearby.called or self.api.refreshPairing.called)

    def test_failed_mutation_has_no_retry_query_or_renegotiation(self):
        self.client.negotiate()
        before = list(self.api.mock_calls)
        failure = dbus.DBusException('Synthetic unknown ACK', name='org.razer.Error.Uncertain')
        self.api.scanNearby.side_effect = failure
        with self.assertRaises(dbus.DBusException) as raised:
            self.client.scan(0, True)
        self.assertIs(raised.exception, failure)
        self.assertEqual(len(self.api.mock_calls), len(before) + 1)
        self.api.scanNearby.assert_called_once()

    def test_generation_operation_or_proxy_replacement_invalidates_handle(self):
        self.client.negotiate()
        self.api.getPairingState.return_value = state(generation=12)
        with self.assertRaises(ValueError):
            self.client.state()
        with self.assertRaises(ValueError):
            self.client.refresh(0)
        with self.assertRaises(ValueError):
            self.client.negotiate()  # Same proxy cannot adopt a replacement registration.
        self.api.getPairingState.return_value = state()
        self.client.negotiate()
        self.api.refreshPairing.return_value = state(operation=0)
        with self.assertRaises(ValueError):
            self.client.refresh(0)
        self.proxy.bus_name = ':1.10'
        with self.assertRaises(ValueError):
            self.client.negotiate()


class PairingWireContractTest(unittest.TestCase):
    def test_introspection_rejects_missing_duplicate_changed_or_extra_methods(self):
        valid = xml()
        validate_introspection(valid)
        for value in ('', b'xml', '<bad', '<node/>', valid.replace('ttqb', 't'),
                      valid.replace('<arg type="q" direction="in"/>', '<arg type="u" direction="in"/>'),
                      valid.replace('</interface>', '<method name="automaticPair"/></interface>'),
                      valid.replace('</interface>', '<method name="getPairingState"/></interface>'),
                      valid.replace('direction="out"', 'direction="in"'), valid + '<!ENTITY injected "x">'):
            if value == valid:
                continue
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_introspection(value)

    def test_capabilities_require_exact_initial_only_safety_contract(self):
        parse_capabilities(CAPABILITIES)
        for changes in ({'schema_version': True}, {'schema_version': 2}, {'initial_only': 1}, {'initial_only': False},
                        {'candidate_pid': 0xab}, {'cancel_is_local': False}, {'requires_isolation': False}, {'extra': True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_capabilities({**CAPABILITIES, **changes})

    def test_strict_snapshot_types_counts_phase_and_verified_identity(self):
        self.assertEqual(parse_pairing_state(state(), 'DOCK123'), state())
        verified = state(phase='verified', identity_generation=31, serial='NAGA123')
        self.assertEqual(parse_pairing_state(verified, 'DOCK123')['serial'], 'NAGA123')
        duplicate = state(phase='results', candidates=(0xe8, 0xe8))
        self.assertEqual(parse_pairing_state(duplicate, 'DOCK123')['candidates'], (0xe8, 0xe8))
        for changes in ({'schema_version': dbus.UInt64(1)}, {'schema_version': True}, {'parent_serial': 'OTHER'}, {'generation': 0},
                        {'generation': (1 << 64) - 1}, {'operation': False}, {'phase': 'unknown'}, {'busy': 1}, {'serial': 'NAGA123'},
                        {'identity_generation': 31}, {'candidates': (0xe8,)}, {'phase': 'pairing', 'busy': False},
                        {'phase': 'results', 'candidates': (False,)}, {'phase': 'results', 'candidates': (0xe8,) * 7},
                        {'phase': 'results', 'candidates': dbus.Array([0xe8], signature='u')}, {'extra': 0}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse_pairing_state(state(**changes), 'DOCK123')
        for changes in ({'serial': ''}, {'serial': 'DOCK123'}, {'serial': 'lowercase'}, {'identity_generation': 0}):
            with self.assertRaises(ValueError):
                parse_pairing_state({**verified, **changes}, 'DOCK123')
