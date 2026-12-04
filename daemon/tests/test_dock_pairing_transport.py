# SPDX-License-Identifier: GPL-2.0-or-later

"""Real expected-token transport; scripted and temporary pinned files only."""

from dataclasses import replace
import errno
import os
from pathlib import Path
import tempfile
import unittest

from daemon.tests.dock_pairing_fakes import Harness, IDLE, SCANNING, RESULTS, VERIFIED, UNCERTAIN
from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
from openrazer_daemon.misc.dock_pairing_transport import PairingControl
from openrazer_daemon.misc.dock_pairing_types import MAX_TOKEN, PairingError, parse_kernel_state
from openrazer_daemon.misc.dock_transport import _Sysfs


class DockPairingTransportTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self)
        self.addCleanup(self.h.owner.close)
        self.addCleanup(lambda: self.assertEqual(list(self.h.io.script), []))

    def error(self, code, function, *args):
        with self.assertRaises(PairingError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def test_constructor_requires_exact_physical_identity_callback_and_owned_io(self):
        parent = self.h.parent
        direct = DeviceRoute('0003:1532:00E8.0001', '0003:1532:00E8.0001')
        for identity in (None, replace(parent, route=direct), replace(parent, serial='UNKNOWN_BAD'), replace(parent, generation=True),
                         replace(parent, generation=0), replace(parent, generation=MAX_TOKEN)):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                PairingControl(identity, self.h.current, self.h.io)
        for current, io in ((None, self.h.io), (self.h.current, None), (self.h.current, object())):
            with self.assertRaises(ValueError):
                PairingControl(parent, current, io)
        with self.assertRaises(AttributeError):
            self.h.control.parent = parent
        other = PairingControl(DeviceIdentity(parent.route, parent.serial, parent.generation), self.h.current, self.h.io)
        self.error('StaleRegistration', other.state)
        self.assertEqual(self.h.io.calls, [])

    def test_refresh_is_one_passive_read_and_errors_are_sanitized(self):
        self.h.io.step('read', 'pairing_state', IDLE)
        self.assertEqual(self.h.control.state(), parse_kernel_state(IDLE))
        for number, code in ((errno.ENOENT, 'NotSupported'), (errno.EOPNOTSUPP, 'NotSupported'), (errno.EAGAIN, 'NotReady'),
                             (errno.ENODEV, 'NotReady'), (errno.ESTALE, 'StaleRegistration'), (errno.EIO, 'Unavailable')):
            self.h.io.step('read', 'pairing_state', OSError(number, 'PRIVATE_SERIAL /private/path'))
            error = self.error(code, self.h.control.state)
            self.assertNotIn('PRIVATE', str(error))
            self.assertTrue(error.__suppress_context__)
        self.h.io.step('read', 'pairing_state', b'1:17:24:5:0:31:DOCK123\n')
        self.error('Unavailable', self.h.control.state)

    def test_one_exact_scan_write_then_cached_poll(self):
        self.h.scan_script(SCANNING)
        started = self.h.control.scan(parse_kernel_state(IDLE))
        self.assertEqual(started, parse_kernel_state(SCANNING))
        self.h.io.step('read', 'pairing_state', RESULTS)
        self.assertEqual(self.h.control.poll_scan(started), parse_kernel_state(RESULTS))
        self.assertEqual([call[0] for call in self.h.io.calls], ['write', 'read', 'read'])

    def test_pair_needs_single_naga_and_literal_isolation_ack_before_io(self):
        expected = parse_kernel_state(RESULTS)
        for state, pid, ack in ((None, 0xe8, True), (parse_kernel_state(IDLE), 0xe8, True), (expected, 0xab, True),
                                (expected, True, True), (expected, 0xe8, 1), (replace(expected, candidates=(0xe8, 0xe8)), 0xe8, True)):
            self.error('InvalidArgument', self.h.control.pair, state, pid, ack)
        self.assertEqual(self.h.io.calls, [])
        self.h.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
        self.h.io.step('read', 'pairing_state', VERIFIED)
        self.assertEqual(self.h.control.pair(expected, 0xe8, True), parse_kernel_state(VERIFIED))

    def test_write_failure_has_no_retry_readback_or_rollback(self):
        for kind, expected, args in (('scan', IDLE, ()), ('pair', RESULTS, (0xe8, True)), ('reconcile', UNCERTAIN, ())):
            for failure in (OSError(errno.EBUSY, 'private'), OSError(errno.ETIMEDOUT, 'private'), KeyboardInterrupt()):
                self.h.io.step('write', {'scan': 'pairing_scan', 'pair': 'pairing_select', 'reconcile': 'pairing_reconcile'}[kind], failure)
                before = len(self.h.io.calls)
                self.error('Uncertain', getattr(self.h.control, kind), parse_kernel_state(expected), *args)
                self.assertEqual(len(self.h.io.calls), before + 1)

    def test_failed_or_malformed_postwrite_observation_never_becomes_success(self):
        for result in (OSError(errno.EAGAIN, 'private'), b'invalid\n', UNCERTAIN, RESULTS, b'1:17:24:3:0:0:-\n'):
            self.h.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
            self.h.io.step('read', 'pairing_state', result)
            self.error('Uncertain', self.h.control.pair, parse_kernel_state(RESULTS), 0xe8, True)

    def test_stale_instance_and_scan_never_adopt_foreign_observations(self):
        for result in (b'1:18:24:5:0:31:NAGA123\n', b'1:17:25:5:0:31:NAGA123\n'):
            self.h.io.step('write', 'pairing_select', b'1:17:24:00e8:isolated\n')
            self.h.io.step('read', 'pairing_state', result)
            self.error('StaleRegistration', self.h.control.pair, parse_kernel_state(RESULTS), 0xe8, True)
        self.h.io.step('read', 'pairing_state', b'1:17:25:2:1:00e8:0:-\n')
        self.error('StaleRegistration', self.h.control.poll_scan, parse_kernel_state(SCANNING))

    def test_reconcile_is_one_explicit_write_and_accepts_only_verified_or_new_empty_generation(self):
        for data in (b'1:17:25:0:0:0:-\n', VERIFIED):
            self.h.io.step('write', 'pairing_reconcile', b'1:17:24\n')
            self.h.io.step('read', 'pairing_state', data)
            self.assertEqual(self.h.control.reconcile(parse_kernel_state(UNCERTAIN)), parse_kernel_state(data))
        for data in (b'1:17:24:0:0:0:-\n', b'1:17:26:0:0:0:-\n', b'1:17:25:5:0:31:NAGA123\n', UNCERTAIN):
            self.h.io.step('write', 'pairing_reconcile', b'1:17:24\n')
            self.h.io.step('read', 'pairing_state', data)
            self.error('Uncertain', self.h.control.reconcile, parse_kernel_state(UNCERTAIN))

    def test_scan_bounds_invalid_poll_and_retired_close_do_no_io(self):
        self.error('NotReady', self.h.control.scan, parse_kernel_state(RESULTS))
        self.error('Unavailable', self.h.control.scan, replace(parse_kernel_state(IDLE), scan=MAX_TOKEN - 1))
        for expected in (None, parse_kernel_state(IDLE), parse_kernel_state(RESULTS)):
            self.error('InvalidArgument', self.h.control.poll_scan, expected)
        self.h.control.retire()
        self.error('StaleRegistration', self.h.control.state)
        self.h.control.close()
        self.h.control.close()
        self.assertEqual(self.h.io.calls, [])
        self.assertEqual(self.h.io.closes, 1)

    def test_pin_follows_original_directory_not_a_reused_path_and_rejects_symlink_file(self):
        with tempfile.TemporaryDirectory(prefix='pairing-pin-') as temporary:
            path = Path(temporary) / 'control'
            path.mkdir()
            (path / 'pairing_state').write_bytes(IDLE)
            directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            io = _Sysfs(path, self.h.parent.serial, directory=directory)
            control = PairingControl(self.h.parent, self.h.current, io)
            try:
                original = path.with_name('original')
                path.rename(original)
                path.mkdir()
                (path / 'pairing_state').write_bytes(VERIFIED)
                self.assertEqual(control.state(), parse_kernel_state(IDLE))
                (original / 'pairing_state').unlink()
                (original / 'pairing_state').symlink_to(path / 'pairing_state')
                self.error('Unavailable', control.state)
            finally:
                control.close()
            with self.assertRaises(OSError):
                os.fstat(directory)
