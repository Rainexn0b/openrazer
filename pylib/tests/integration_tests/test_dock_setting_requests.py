# SPDX-License-Identifier: GPL-2.0-or-later

"""Async test-only RPCs; the real child still advertises metadata only.

FakeSettingABI models only versioned sysfs success/failure, NOT RF framing or
readback. Separate real-source sanitized C tests cover the kernel contract.
"""

import errno
import json
import threading
import unittest

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.misc.dock_settings import DockSettingsStore
from openrazer_daemon.misc.dock_transport import DockSetting, parse_response
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


class FakeSettingABI:
    def __init__(self, original, fixture):
        self.original, self.fixture = original, fixture
        self.rate, self.writes = 1000, 0
        self.fail_write = self.hold_write = False

    def target(self):
        return parse_response((self.fixture.root / 'mouse_identity').read_bytes())[0]

    def read(self, name):
        if name == 'mouse_poll_rate':
            return self.target().header() + f':{self.rate}\n'.encode('ascii')
        return self.original.read(name)

    def write(self, name, payload):
        if name != 'mouse_poll_rate':
            raise AssertionError('Unexpected setting file')
        target, values = parse_response(payload, DockSetting.POLL_RATE)
        if target != self.target():
            raise OSError(errno.ESTALE, 'Fake kernel target changed')
        self.rate, self.writes = values[0], self.writes + 1
        if self.hold_write:
            self.hold_write = False
            self.fixture.ready.send('setting-held')
            if not self.fixture.release.wait(5):
                raise OSError(errno.ETIMEDOUT, 'Missing test release')
        if self.fail_write:
            self.fail_write = False
            raise OSError(errno.ETIMEDOUT, 'Physical outcome unconfirmed')

    def close(self):
        self.original.close()


class SettingFixture(lifecycle_harness.LifecycleFixture):
    def settings_store(self):
        return DockSettingsStore(self.root / 'requested.json')

    def control(self, *args):
        control = super().control(*args)
        self.abi = FakeSettingABI(control._io, self)
        control._io = self.abi
        return control

    def identity(self):
        with self.state.lock:
            return self.collection['NAGA123'].identity

    def deliver(self, future, reply, failure, reading=False):
        def done(completed):
            try:
                result, error = completed.result(), None
            except Exception as caught:
                result, error = None, str(caught)

            def emit():
                if error is not None:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                elif reading:
                    reply(result.observed[0])
                else:
                    reply()
                return False
            self.idle_add(emit)
        future.add_done_callback(done)

    @dbus.service.method('test.fixture', out_signature='u', async_callbacks=('reply', 'failure'))
    def readPoll(self, reply, failure):
        self.deliver(self.manager.read_setting(self.identity(), DockSetting.POLL_RATE), reply, failure, reading=True)

    @dbus.service.method('test.fixture', in_signature='u', async_callbacks=('reply', 'failure'))
    def writePoll(self, rate, reply, failure):
        self.deliver(self.manager.write_setting(self.identity(), DockSetting.POLL_RATE, (int(rate),)), reply, failure)

    @dbus.service.method('test.fixture', async_callbacks=('reply', 'failure'))
    def restorePoll(self, reply, failure):
        self.deliver(self.manager.restore_setting(self.identity(), DockSetting.POLL_RATE), reply, failure)

    @dbus.service.method('test.fixture', out_signature='s')
    def settingSnapshot(self):
        snapshot = self.manager.setting_snapshot(self.identity(), DockSetting.POLL_RATE)
        return json.dumps({'requested': snapshot.requested, 'observed': snapshot.observed, 'pending': snapshot.pending,
                           'status': snapshot.observation_status, 'persisted': snapshot.requested_persisted})

    @dbus.service.method('test.fixture', out_signature='s')
    def persistedIntent(self):
        return self.manager.settings.path.read_text()

    @dbus.service.method('test.fixture', out_signature='u')
    def physicalRate(self):
        return self.abi.rate

    @dbus.service.method('test.fixture', out_signature='u')
    def writeCount(self):
        return self.abi.writes

    @dbus.service.method('test.fixture')
    def failNextWrite(self):
        self.abi.fail_write = True

    @dbus.service.method('test.fixture')
    def holdNextWrite(self):
        self.release.clear()
        self.abi.hold_write = True


class DockSettingBusTest(unittest.TestCase):
    FIXTURE = SettingFixture
    setUp = lifecycle_harness.DockLifecycleBusTest.setUp
    stop_fixture = lifecycle_harness.DockLifecycleBusTest.stop_fixture
    controller: object
    ready: object

    def test_async_settings_use_observed_values_and_leave_child_advertisements_unchanged(self):
        mouse = RazerMouse('NAGA123')
        self.assertFalse(mouse.has('poll_rate'))
        self.assertEqual(int(self.controller.readPoll()), 1000)
        self.controller.writePoll(8000)
        self.assertEqual(int(self.controller.readPoll()), 8000)
        result = json.loads(self.controller.settingSnapshot())
        self.assertEqual(result, {'requested': [8000], 'observed': [8000], 'pending': False, 'status': 'confirmed', 'persisted': True})
        self.assertEqual(json.loads(self.controller.persistedIntent()), {'schema_version': 1, 'requests': [
            {'serial': 'NAGA123', 'setting': 'mouse_poll_rate', 'values': [8000]}]})
        self.assertEqual(int(self.controller.writeCount()), 1)
        self.assertFalse(RazerMouse('NAGA123').has('supported_poll_rates'))

    def test_failed_physical_outcome_is_never_saved_as_observed_or_automatically_retried(self):
        self.controller.failNextWrite()
        with self.assertRaises(dbus.DBusException):
            self.controller.writePoll(8000)
        result = json.loads(self.controller.settingSnapshot())
        self.assertEqual(result['requested'], [8000])
        self.assertIsNone(result['observed'])
        self.assertTrue(result['pending'])
        self.assertEqual(result['status'], 'unconfirmed')
        self.assertEqual(int(self.controller.physicalRate()), 8000)
        with self.assertRaises(dbus.DBusException):
            self.controller.restorePoll()
        self.assertEqual(int(self.controller.writeCount()), 1)
        self.controller.setState('up', 'NAGA123', 1)
        self.assertEqual(int(self.controller.writeCount()), 1)
        self.controller.restorePoll()
        self.assertEqual(int(self.controller.writeCount()), 2)
        self.assertFalse(json.loads(self.controller.settingSnapshot())['pending'])

    def test_glib_dispatch_stays_responsive_during_a_setting_write(self):
        self.controller.holdNextWrite()
        errors = []

        def write():
            bus = dbus.SessionBus(private=True)
            try:
                control = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                control.writePoll(8000)
            except BaseException as error:
                errors.append(error)
            finally:
                bus.close()
        worker = threading.Thread(target=write)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'setting-held')
            self.assertTrue(self.controller.ping(timeout=2))
            result = json.loads(self.controller.settingSnapshot())
            self.assertTrue(result['pending'])
            self.assertIsNone(result['observed'])
            self.assertTrue(worker.is_alive())
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(self.controller.settingSnapshot())['observed'], [8000])
