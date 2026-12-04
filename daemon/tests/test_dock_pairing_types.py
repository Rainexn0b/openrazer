# SPDX-License-Identifier: GPL-2.0-or-later

"""Canonical cached status and immutable observations; all identities synthetic."""

from dataclasses import replace
import unittest

from daemon.tests.dock_pairing_fakes import IDLE, SCANNING, RESULTS, VERIFIED, UNCERTAIN
from openrazer_daemon.misc.dock_pairing_types import MAX_TOKEN, KernelPairingState, PairingError, PairingSnapshot, parse_kernel_state


class DockPairingTypesTest(unittest.TestCase):
    def test_canonical_kernel_states_preserve_duplicates_not_apparent_uniqueness(self):
        for data, phase in ((IDLE, 'idle'), (SCANNING, 'scanning'), (RESULTS, 'results'), (VERIFIED, 'verified'), (UNCERTAIN, 'uncertain')):
            result = parse_kernel_state(data)
            self.assertEqual(result.phase, phase)
            self.assertEqual(result.token, (17, 23 if phase == 'idle' else 24))
        self.assertEqual(parse_kernel_state(b'1:17:24:2:2:00e8:00e8:0:-\n').candidates, (0xe8, 0xe8))
        self.assertEqual(parse_kernel_state(b'1:17:24:2:6:0001:00e8:00ab:1234:abcd:fffe:0:-\n').candidates,
                         (1, 0xe8, 0xab, 0x1234, 0xabcd, 65534))
        self.assertEqual(parse_kernel_state(f'1:{MAX_TOKEN - 1}:{MAX_TOKEN - 1}:0:0:0:-\n'.encode()).token,
                         (MAX_TOKEN - 1, MAX_TOKEN - 1))

    def test_malformed_framing_types_counts_phases_and_serials_are_fixed_errors(self):
        bad = [None, '', bytearray(IDLE), memoryview(IDLE), b'', IDLE[:-1], IDLE + b'\n', IDLE[:-1] + b'\r\n', b'x' * 257 + b'\n',
               b'1:17:24:2:1:00E8:0:-\n', b'1:17:24:2:1:0e8:0:-\n', b'1:17:24:2:1:ffff:0:-\n', b'1:17:24:2:1:0000:0:-\n',
               b'1:17:24:2:2:00e8:0:-\n', b'1:17:24:2:1:00e8:00ab:0:-\n', b'1:17:24:2:7:0:-\n']
        fields = IDLE[:-1].split(b':')
        for index, replacements in ((0, (b'2', b'01')), (1, (b'0', b'01', b'+1', b'-1', b' 1', str(MAX_TOKEN).encode(), b'9' * 21)),
                                    (2, (b'0', b'01', b'1.0', b'1\x00', str(MAX_TOKEN + 1).encode())),
                                    (3, (b'7', b'00', b'-1', b'1.0')), (4, (b'00', b'-1', b'1')), (5, (b'1', b'00')), (6, (b'', b'abc', b'\xff', b'--'))):
            for value in replacements:
                changed = list(fields)
                changed[index] = value
                bad.append(b':'.join(changed) + b'\n')
        for serial in (b'-', b'lowercase', b'A' * 23, b'NAGA_123', b'NAGA123\n', b'NAGA123\x00', b'\xff'):
            bad.append(b'1:17:24:5:0:31:' + serial + b'\n')
        bad.extend((b'1:17:24:5:0:0:NAGA123\n', b'1:17:24:0:0:1:NAGA123\n', b'1:17:24:1:1:00e8:0:-\n'))
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(PairingError) as raised:
                    parse_kernel_state(data)
                self.assertEqual(str(raised.exception), '[Errno 5] Dock pairing: Unavailable')

    def test_kernel_values_reject_coercions_and_hide_serial_from_repr(self):
        state = parse_kernel_state(VERIFIED)
        self.assertNotIn('NAGA123', repr(state))
        for changes in ({'instance': True}, {'scan': 1.0}, {'phase': 'unknown'}, {'candidates': []}, {'identity_generation': True}, {'serial': 'A' * 23}):
            with self.subTest(changes=changes), self.assertRaises(PairingError):
                replace(state, **changes)
        for candidates in ((True,), (0,), (65535,), (0xe8,) * 7):
            with self.assertRaises(PairingError):
                KernelPairingState(1, 1, 'results', candidates)

    def test_snapshot_contract_rejects_incoherent_authority(self):
        state = PairingSnapshot(1)
        for changes in ({'generation': True}, {'generation': MAX_TOKEN}, {'operation': False}, {'operation': MAX_TOKEN},
                        {'phase': 'made-up'}, {'busy': 1}, {'candidates': (0xe8,)}, {'serial': 'NAGA123'}, {'identity_generation': 1}):
            with self.subTest(changes=changes), self.assertRaises(PairingError):
                replace(state, **changes)
        verified = PairingSnapshot(1, 2, 'verified', False, (), 31, 'NAGA123')
        self.assertNotIn('NAGA123', repr(verified))
        with self.assertRaises(AttributeError):
            verified.serial = 'OTHER'
