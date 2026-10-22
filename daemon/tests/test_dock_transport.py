# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit candidate daemon boundary, against scripts and temporary files only."""

from collections import deque
import errno
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute
from openrazer_daemon.misc.dock_transport import (
    DockControl, DockDisconnectedError, DockSetting, DockTarget, parse_response, validate_values,
)


PARENT = '0003:1532:00A4.0001'
TARGET = DockTarget(17, 23, 'NAGA123')
IDENTITY = TARGET.header() + b'\n'


class ScriptIO:
    def __init__(self, test):
        self.test = test
        self.script = deque()
        self.calls = []

    def step(self, operation, name, payload=None):
        self.script.append((operation, name, payload))

    def up(self):
        self.step('read', 'mouse_connected', b'1\n')

    def run(self, operation, name, payload=None):
        self.test.assertFalse(self.test.lock._is_owned(), 'Collection lock held across sysfs I/O')
        self.calls.append((operation, name, payload))
        self.test.assertTrue(self.script, 'Unexpected sysfs operation')
        expected_operation, expected_name, result = self.script.popleft()
        self.test.assertEqual((operation, name), (expected_operation, expected_name))
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return result(payload)
        if operation == 'write':
            self.test.assertEqual(payload, result)
            return None
        return result

    def read(self, name):
        return self.run('read', name)

    def write(self, name, payload):
        return self.run('write', name, payload)


class DockTransportTest(unittest.TestCase):
    def setUp(self):
        self.lock = threading.RLock()
        self.collection = DeviceCollection()
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.parent = self.collection[PARENT].identity
        self.io = ScriptIO(self)
        self.control = DockControl('/fake/' + PARENT, self.parent, self.current, io=self.io)
        self.owner = None
        self.mouse = self.control.bind(TARGET, lambda child: self.owner is child)
        self.owner = self.mouse
        self.addCleanup(self.control.close)
        self.addCleanup(lambda: self.assertEqual(list(self.io.script), []))

    def current(self, identity):
        with self.lock:
            return self.collection.is_current(identity)

    def assert_errno(self, code, callback, *args):
        with self.assertRaises(OSError) as raised:
            callback(*args)
        self.assertEqual(raised.exception.errno, code)
        return raised.exception

    def test_constructor_bind_and_close_are_io_free(self):
        for owner, field, value in ((self.control, 'parent', self.parent), (self.mouse, 'target', TARGET), (self.mouse, 'control', self.control)):
            with self.assertRaises(AttributeError):
                setattr(owner, field, value)
        self.mouse.retire()
        self.mouse.close()
        self.control.close()
        self.control.close()
        self.assertEqual(self.io.calls, [])
        self.assert_errno(errno.ESTALE, self.mouse.read, DockSetting.POLL_RATE)

    def test_exact_parent_record_required_not_equal_looking_replacement(self):
        reconstructed = DeviceIdentity(self.parent.route, self.parent.serial, self.parent.generation)
        self.assertEqual(reconstructed, self.parent)
        other = DockControl('/fake/' + PARENT, reconstructed, self.current, io=self.io)
        self.assert_errno(errno.ESTALE, other.discover)
        del self.collection[PARENT]
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.assert_errno(errno.ESTALE, self.control.discover)
        self.assertEqual(self.io.calls, [])

    def test_parent_validation_rejects_logical_or_unknown_routes(self):
        bad = [DeviceIdentity(DeviceRoute('0003:1532:00E8.0001', '0003:1532:00E8.0001'), 'DOCK123', 1),
               DeviceIdentity(DeviceRoute(PARENT, PARENT), 'Unknown_Dock', 1),
               DeviceIdentity(DeviceRoute(PARENT, PARENT), 'DOCK123', True),
               DeviceIdentity(DeviceRoute(PARENT, PARENT), 'DOCK123', 0)]
        for identity in bad:
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                DockControl('/fake/' + identity.route.device_id, identity, self.current, io=self.io)
        with self.assertRaises(ValueError):
            DockControl('/fake/wrong-interface', self.parent, self.current, io=self.io)
        with self.assertRaises(ValueError):
            self.control.bind(DockTarget(17, 23, 'DOCK123'), lambda child: True)

    def test_discovery_requires_link_and_versioned_identity_and_rechecks_parent(self):
        self.io.up()
        self.io.step('read', 'mouse_identity', IDENTITY)
        self.io.up()
        self.assertEqual(self.control.discover(), TARGET)
        self.assertEqual([name for _, name, _ in self.io.calls], ['mouse_connected', 'mouse_identity', 'mouse_connected'])

    def test_explicit_down_stops_before_rf_traffic(self):
        self.io.step('read', 'mouse_connected', b'0\n')
        error = self.assert_errno(errno.ENOTCONN, self.control.discover)
        self.assertIsInstance(error, DockDisconnectedError)

    def test_unknown_or_io_failure_is_never_confirmed_disconnection(self):
        for error in (OSError(errno.EAGAIN, 'Unknown'), OSError(errno.ENODEV, 'Source missing'),
                      OSError(errno.ENOTCONN, 'Unverified route error'),
                      OSError(errno.ETIMEDOUT, 'Timed out'), OSError(errno.ENODATA, 'No identity')):
            with self.subTest(code=error.errno):
                self.io.step('read', 'mouse_connected', error)
                self.assertIs(self.assert_errno(error.errno, self.control.discover), error)
                self.assertNotIsInstance(error, DockDisconnectedError)
        for content in (b'', b'0', b'1', b'2\n', b'0\n\n', b' 0\n', '0\n', bytearray(b'0\n')):
            self.io.step('read', 'mouse_connected', content)
            self.assert_errno(errno.EPROTO, self.control.discover)

    def test_identity_failure_stops_without_a_followup_query(self):
        for value in (b'', b'1:17:23:1:00e9:OTHER\n', DockTarget(17, 23, 'DOCK123').header() + b'\n',
                      OSError(errno.EOPNOTSUPP, 'Different mouse')):
            with self.subTest(value=value):
                self.io.up()
                self.io.step('read', 'mouse_identity', value)
                self.assert_errno(value.errno if isinstance(value, OSError) else errno.EPROTO, self.control.discover)

    def test_read_matches_complete_kernel_target_without_adopting_replacement(self):
        for target in (DockTarget(18, 23, TARGET.serial), DockTarget(17, 24, TARGET.serial), DockTarget(17, 23, 'OTHER')):
            with self.subTest(target=target):
                self.io.up()
                self.io.step('read', 'mouse_poll_rate', target.header() + b':8000\n')
                self.assert_errno(errno.ESTALE, self.mouse.read, DockSetting.POLL_RATE)
                self.assertEqual(self.mouse.target, TARGET)

    def test_every_readable_setting_uses_its_fixed_file_and_native_values(self):
        for setting, values in samples().items():
            if setting is DockSetting.LIGHTING:
                continue
            with self.subTest(setting=setting):
                self.io.up()
                self.io.step('read', setting.value, payload(values))
                self.io.up()
                result = self.mouse.read(setting)
                self.assertEqual(result, values)
                self.assertTrue(all(type(value) is int for value in result))
        self.assert_errno(errno.EOPNOTSUPP, self.mouse.read, DockSetting.LIGHTING)

    def test_writes_use_one_exact_guarded_payload_without_extra_readback(self):
        for setting, values in samples().items():
            with self.subTest(setting=setting):
                self.io.up()
                self.io.step('write', setting.value, payload(values))
                self.io.up()
                self.assertIsNone(self.mouse.write(setting, values))

    def test_uncertain_write_and_postwrite_down_do_not_retry_or_rollback(self):
        for code in (errno.EIO, errno.EBUSY, errno.ESTALE, errno.ETIMEDOUT):
            self.io.up()
            self.io.step('write', 'mouse_poll_rate', OSError(code, 'Unconfirmed physical outcome'))
            self.assert_errno(code, self.mouse.write, DockSetting.POLL_RATE, (8000,))
        self.io.up()
        self.io.step('write', 'mouse_poll_rate', payload((8000,)))
        self.io.step('read', 'mouse_connected', b'0\n')
        self.assert_errno(errno.ENOTCONN, self.mouse.write, DockSetting.POLL_RATE, (8000,))

    def test_parent_or_child_retires_at_every_io_boundary(self):
        for mode in ('discover', 'read', 'write'):
            for position in range(3):
                for parent in (False, True):
                    with self.subTest(mode=mode, position=position, parent=parent):
                        current = [True]
                        control = DockControl('/fake/' + PARENT, self.parent, lambda identity: current[0], io=self.io)
                        mouse = control.bind(TARGET, lambda child: current[0])
                        for index in range(position + 1):
                            operation = 'write' if mode == 'write' and index == 1 else 'read'
                            name = 'mouse_connected' if index != 1 else 'mouse_identity' if mode == 'discover' else 'mouse_poll_rate'
                            result = b'1\n' if index != 1 else IDENTITY if mode == 'discover' else payload((8000,))
                            if index == position:
                                def retire(_payload, result=result, control=control, mouse=mouse, parent=parent):
                                    if parent:
                                        control.retire()
                                    else:
                                        current[0] = False
                                    return result
                                result = retire
                            self.io.step(operation, name, result)
                        callback, args = (control.discover, ()) if mode == 'discover' else (getattr(mouse, mode), (DockSetting.POLL_RATE,))
                        if mode == 'write':
                            args += ((8000,),)
                        self.assert_errno(errno.ESTALE, callback, *args)
                        control.close()

    def test_invalid_vectors_do_no_io_and_never_coerce_or_clamp(self):
        for setting, valid in samples().items():
            for invalid in ((), list(valid), tuple(True for _ in valid), valid + (0,) * 17, ('8000',), (65536,), (-1,)):
                with self.subTest(setting=setting, invalid=invalid), self.assertRaises(ValueError):
                    self.mouse.write(setting, invalid)
        for setting, values in ((DockSetting.POLL_RATE, (250,)), (DockSetting.DPI, (99, 50000)),
                                (DockSetting.DPI_STAGES, (2, 1, 800, 800)), (DockSetting.SCROLL_MODE, (3,)),
                                (DockSetting.LIGHTING, (0, 7, 1)), (DockSetting.LIGHTING, (3, 9, 0, 3, 0, 0, 0)),
                                (DockSetting.LIGHTING, (1, 1, 256, 0, 0))):
            with self.assertRaises(ValueError):
                self.mouse.write(setting, values)
        self.assertEqual(self.io.calls, [])

    def test_real_bounded_reader_and_single_write_on_temporary_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / PARENT
            path.mkdir()
            (path / 'device_serial').write_bytes(b'DOCK123\n')
            (path / 'mouse_connected').write_bytes(b'1\n')
            (path / 'mouse_identity').write_bytes(IDENTITY)
            (path / 'mouse_poll_rate').write_bytes(payload((8000,)))
            control = DockControl(path, self.parent, self.current)
            self.addCleanup(control.close)
            self.assertEqual(control.discover(), TARGET)
            mouse = control.bind(TARGET, lambda child: True)
            self.assertEqual(mouse.read(DockSetting.POLL_RATE), (8000,))
            mouse.write(DockSetting.POLL_RATE, (4000,))
            self.assertEqual((path / 'mouse_poll_rate').read_bytes(), payload((4000,)))
            (path / 'mouse_identity').write_bytes(b'X' * 300)
            self.assert_errno(errno.EPROTO, control.discover)
            control.close()

    def test_reused_sysfs_path_never_redirects_a_pinned_parent(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / PARENT
            path.mkdir()
            for name, value in (('device_serial', b'DOCK123\n'), ('mouse_connected', b'1\n'), ('mouse_identity', IDENTITY)):
                (path / name).write_bytes(value)
            control = DockControl(path, self.parent, self.current)
            try:
                self.assertEqual(control.discover(), TARGET)
                directory = control._io._directory
                retired = path.with_name('retired')
                path.rename(retired)
                path.mkdir()
                for name, value in (('device_serial', b'DOCK123\n'), ('mouse_connected', b'1\n'), ('mouse_identity', DockTarget(18, 1, 'OTHER').header() + b'\n')):
                    (path / name).write_bytes(value)
                self.assertEqual(control.discover(), TARGET)
                (retired / 'mouse_connected').unlink()
                self.assert_errno(errno.ENOENT, control.discover)
                # The collection still says the old record is current; a fresh
                # open must nevertheless reject this different physical dock.
                (path / 'device_serial').write_bytes(b'OTHERDOCK\n')
                replacement = DockControl(path, self.parent, self.current)
                self.assert_errno(errno.ESTALE, replacement.discover)
                self.assertIsNone(replacement._io._directory)
                replacement.close()
            finally:
                control.close()
            with self.assertRaises(OSError) as raised:
                os.fstat(directory)
            self.assertEqual(raised.exception.errno, errno.EBADF)

    def test_initial_physical_serial_failure_releases_pin_before_mouse_access(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / PARENT
            path.mkdir()
            for content in (b'', b'OTHERDOCK\n', b'DOCK123', b'DOCK123\n\n', b'DOCK123\0\n', b'DOCK123' + b'X' * 40):
                (path / 'device_serial').write_bytes(content)
                control = DockControl(path, self.parent, self.current)
                self.assert_errno(errno.ESTALE, control.discover)
                self.assertIsNone(control._io._directory)
                control.close()
            (path / 'device_serial').unlink()
            control = DockControl(path, self.parent, self.current)
            self.assert_errno(errno.ENOENT, control.discover)
            self.assertIsNone(control._io._directory)
            control.close()

    def test_short_write_or_close_error_is_not_retried(self):
        # Exercise the actual unbuffered file writer, without touching sysfs.
        control = DockControl('/fake/' + PARENT, self.parent, self.current)
        # The pin itself is exercised with real temporary directories above.
        control._io._directory = 321
        stream = Mock()
        stream.__enter__ = Mock(return_value=stream)
        stream.__exit__ = Mock(return_value=False)
        stream.write.return_value = 1
        with patch('openrazer_daemon.misc.dock_transport.os.open', return_value=654) as opened, \
                patch('openrazer_daemon.misc.dock_transport.os.fdopen', return_value=stream) as wrapped:
            self.assert_errno(errno.EIO, control._io.write, 'mouse_poll_rate', payload((8000,)))
        opened.assert_called_once_with('mouse_poll_rate', os.O_WRONLY | os.O_TRUNC | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=321)
        wrapped.assert_called_once_with(654, 'wb', buffering=0)
        stream.write.assert_called_once()
        stream.reset_mock()
        stream.write.return_value = len(payload((8000,)))
        stream.__exit__.side_effect = OSError(errno.EIO, 'Unconfirmed close')
        with patch('openrazer_daemon.misc.dock_transport.os.open', return_value=654), \
                patch('openrazer_daemon.misc.dock_transport.os.fdopen', return_value=stream):
            self.assert_errno(errno.EIO, control._io.write, 'mouse_poll_rate', payload((8000,)))
        stream.write.assert_called_once()
        control._io._directory = None

    def test_retirement_drains_inflight_io_and_fences_queued_settings(self):
        entered, release, retired, closed, queued = (threading.Event() for _ in range(5))
        errors = []
        gate = self.control._gate

        class GateProbe:
            def __enter__(self):
                if threading.current_thread().name == 'dock-queued-writer':
                    queued.set()
                return gate.__enter__()

            def __exit__(self, *args):
                return gate.__exit__(*args)

        self.control._gate = GateProbe()

        def blocked(_payload):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Missing test release')
            return payload((8000,))

        def call(callback):
            try:
                callback()
            except OSError as error:
                errors.append(error.errno)

        def close():
            self.control.retire()
            retired.set()
            self.control.close()
            closed.set()

        def waiting():
            self.mouse.write(DockSetting.POLL_RATE, (4000,))

        self.io.up()
        self.io.step('read', 'mouse_poll_rate', blocked)
        reader = threading.Thread(target=call, args=(lambda: self.mouse.read(DockSetting.POLL_RATE),))
        reader.start()
        threads = [reader]
        try:
            self.assertTrue(entered.wait(2))
            writer = threading.Thread(target=call, args=(waiting,), name='dock-queued-writer')
            threads.append(writer)
            writer.start()
            self.assertTrue(queued.wait(2))
            closer = threading.Thread(target=close)
            threads.append(closer)
            closer.start()
            self.assertTrue(retired.wait(2))
            self.assertFalse(closed.is_set())
        finally:
            release.set()
            for thread in threads:
                thread.join(3)
                self.assertFalse(thread.is_alive(), 'Candidate session failed to drain')
        self.assertCountEqual(errors, [errno.ESTALE, errno.ESTALE])
        self.assertTrue(closed.is_set())


def samples():
    return {
        DockSetting.POLL_RATE: (8000,), DockSetting.DPI: (50000, 100),
        DockSetting.DPI_STAGES: (2, 2, 100, 50000, 50000, 100), DockSetting.SCROLL_MODE: (2,),
        DockSetting.SCROLL_ACCELERATION: (0,), DockSetting.SCROLL_SMART_REEL: (1,),
        DockSetting.THUMB_BRIGHTNESS: (0,), DockSetting.WHEEL_BRIGHTNESS: (128,), DockSetting.LOGO_BRIGHTNESS: (255,),
        DockSetting.LIGHTING: (3, 9, 0, 2, 0, 0, 0, 128, 128, 128, 255, 255, 255),
    }


def payload(values):
    return TARGET.header() + b':' + b':'.join(str(value).encode('ascii') for value in values) + b'\n'


class DockTextTest(unittest.TestCase):
    def test_stage_count_and_active_indices_and_coordinate_bounds(self):
        for count in range(1, 6):
            for active in range(1, count + 1):
                values = (active, count) + (100, 50000) * count
                self.assertEqual(parse_response(payload(values), DockSetting.DPI_STAGES), (TARGET, values))
            for values in ((0, count) + (100, 50000) * count, (count + 1, count) + (100, 50000) * count,
                           (1, count) + (100, 50000) * count + (800, 800), (1, count) + (100, 50000) * (count - 1),
                           (1, count) + (100, 50000) * (count - 1) + (100, 50001)):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    validate_values(DockSetting.DPI_STAGES, values)

    def test_exact_identity_and_all_setting_shapes(self):
        self.assertEqual(parse_response(IDENTITY), (TARGET, ()))
        for setting, values in samples().items():
            self.assertEqual(parse_response(payload(values), setting), (TARGET, values))
        maximum = DockTarget((1 << 64) - 1, (1 << 64) - 1, 'A' * 22)
        self.assertEqual(parse_response(maximum.header() + b'\n'), (maximum, ()))

    def test_header_and_payload_corruption_are_rejected(self):
        bad = [IDENTITY[:-1], IDENTITY + b'\n', IDENTITY + b'\0', IDENTITY.replace(b'\n', b':8000\n'),
               b' ' + IDENTITY, IDENTITY.decode(), bytearray(IDENTITY), b'', b'X' * 256 + b'\n']
        for old, replacements in ((b'1:17:', (b'2:17:', b'1:0:', b'1:017:', b'1:+17:', b'1:18446744073709551616:')),
                                  (b':23:', (b':0:', b':023:', b':18446744073709551616:')),
                                  (b':1:00e8:', (b':2:00e8:', b':1:00E8:', b':1:00a4:', b':1:00e9:')),
                                  (b'NAGA123', (b'', b'a', b'A' * 23, b'A_B', b'A\0B', b'\xff'))):
            bad.extend(IDENTITY.replace(old, new) for new in replacements)
        for data in bad:
            with self.subTest(data=data), self.assertRaises(OSError) as raised:
                parse_response(data)
            self.assertEqual(raised.exception.errno, errno.EPROTO)
        for ending in (b'', b':0', b':08000', b':+8000', b':8000:0', b':8000 ', b':65536', b':8000\n'):
            with self.subTest(ending=ending), self.assertRaises(OSError):
                parse_response(TARGET.header() + ending + b'\n', DockSetting.POLL_RATE)

    def test_lighting_exact_arities_and_bounds(self):
        for zone in range(3):
            for effect, args in ((0, ()), (1, (0, 128, 255)), (2, ()), (3, ()), (4, (0, 128, 255)),
                                 (5, (0, 0, 0, 255, 255, 255)), (6, (4, 0, 128, 255)), (7, (2,))):
                values = (zone, effect) + args
                if zone == 0 and effect == 7:
                    with self.assertRaises(ValueError):
                        validate_values(DockSetting.LIGHTING, values)
                else:
                    validate_values(DockSetting.LIGHTING, values)
                    with self.assertRaises(ValueError):
                        validate_values(DockSetting.LIGHTING, values + (0,))
        validate_values(DockSetting.LIGHTING, (3, 8))
        for start in range(3):
            for end in range(start, 3):
                validate_values(DockSetting.LIGHTING, (3, 9, start, end) + (255,) * (3 * (end - start + 1)))
