# SPDX-License-Identifier: GPL-2.0-or-later

"""Actual logical service/coordinator on a private bus and temporary fake sysfs."""

import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import traceback
import unittest
from unittest.mock import Mock

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.dbus_services.dock import DockNagaService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_lifecycle import DeviceLifecycle
from openrazer_daemon.misc.dock_lifecycle import DockLifecycle
from openrazer_daemon.misc.dock_transport import DockControl, DockTarget


PARENT = '0003:1532:00A4.0001'


class LifecycleFixture(dbus.service.Object):
    def __init__(self, bus, loop, root, ready):
        from gi.repository import GLib
        self.loop, self.root, self.ready = loop, root, ready
        self.idle_add = GLib.idle_add
        self.release = threading.Event()
        self.release.set()
        self.hold = False
        self.name = dbus.service.BusName('org.razer', bus)
        self.state = DeviceLifecycle()
        self.collection = DeviceCollection()
        self.collection.add(PARENT, 'DOCK123', Mock())
        self.parent = self.collection[PARENT].identity
        self.manager = DockLifecycle(self.state, self.collection, lambda session, current: DockNagaService(session, current, 'test'),
                                     control_factory=self.control, settings=self.settings_store())
        super().__init__(bus, '/test/dock')

    def settings_store(self):
        return None

    def bootstrap(self):
        self.manager.refresh(self.parent, self.root).result(5)

    def close_fixture(self):
        return self.manager.close()

    def control(self, *args):
        fixture = self

        class HeldControl(DockControl):
            def discover(self):
                if fixture.hold:
                    fixture.hold = False
                    fixture.ready.send('held')
                    if not fixture.release.wait(5):
                        raise OSError('Missing test release')
                return super().discover()
        return HeldControl(*args)

    @dbus.service.method('test.fixture', in_signature='ssu', out_signature='s', async_callbacks=('reply', 'failure'))
    def setState(self, state, serial, generation, reply, failure):
        # These are test-owned regular files, never actual kernel sysfs.
        if state == 'up':
            target = DockTarget(1, int(generation), str(serial))
            (self.root / 'mouse_identity').write_bytes(target.header() + b'\n')
        (self.root / 'mouse_connected').write_bytes({'up': b'1\n', 'down': b'0\n', 'unknown': b''}[str(state)])

        def done(future):
            try:
                identity = future.result()
                result, error = identity.serial if identity is not None else '', None
            except Exception as caught:
                result, error = None, str(caught)

            def deliver():
                if error is None:
                    reply(result)
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            self.idle_add(deliver)
        self.manager.refresh(self.parent, self.root).add_done_callback(done)

    @dbus.service.method('test.fixture', out_signature='as')
    def serials(self):
        with self.state.lock:
            return self.collection.serials()

    @dbus.service.method('test.fixture')
    def holdNext(self):
        self.release.clear()
        self.hold = True

    @dbus.service.method('test.fixture')
    def releaseWorker(self):
        self.release.set()

    @dbus.service.method('test.fixture', out_signature='b')
    def ping(self):
        return True

    @dbus.service.method('test.fixture')
    def quit(self):
        self.release.set()
        self.loop.quit()


def run_fixture(ready, fixture_class=LifecycleFixture):
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    fixture = None
    with tempfile.TemporaryDirectory(prefix='dock-lifecycle-') as temporary:
        try:
            DBusGMainLoop(set_as_default=True)
            root = Path(temporary) / PARENT
            root.mkdir()
            (root / 'device_serial').write_bytes(b'DOCK123\n')
            (root / 'mouse_connected').write_bytes(b'1\n')
            (root / 'mouse_identity').write_bytes(DockTarget(1, 1, 'NAGA123').header() + b'\n')
            loop = GLib.MainLoop()
            fixture = fixture_class(dbus.SessionBus(), loop, root, ready)
            fixture.bootstrap()
        except BaseException:
            ready.send(traceback.format_exc())
            raise
        else:
            ready.send(None)
            loop.run()
        finally:
            if fixture is not None:
                if not fixture.close_fixture():
                    raise RuntimeError('Logical service cleanup did not drain')
                if fixture.state.workers or fixture.state.claims or fixture.state.quarantined:
                    raise RuntimeError('Logical service shutdown leaked ownership')
                fixture.remove_from_connection()
            ready.close()


class DockLifecycleBusTest(unittest.TestCase):
    FIXTURE = LifecycleFixture

    def setUp(self):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            self.skipTest('Use scripts/ci/test-isolated.py; never use the desktop bus')
        self.assertFalse(dbus.SessionBus().name_has_owner('org.razer'))
        context = multiprocessing.get_context('spawn')
        self.ready, child_ready = context.Pipe(duplex=False)
        self.addCleanup(self.ready.close)
        self.process = context.Process(target=run_fixture, args=(child_ready, self.FIXTURE))
        try:
            self.process.start()
        except BaseException:
            self.process.close()
            raise
        finally:
            child_ready.close()
        self.addCleanup(self.stop_fixture)
        self.assertTrue(self.ready.poll(10), 'Logical service fixture did not become ready')
        self.assertIsNone(self.ready.recv())
        self.controller = dbus.Interface(dbus.SessionBus().get_object('org.razer', '/test/dock'), 'test.fixture')

    def stop_fixture(self):
        failure = None
        if self.process.is_alive():
            try:
                controller = dbus.Interface(dbus.SessionBus().get_object('org.razer', '/test/dock'), 'test.fixture')
                controller.quit()
            except dbus.DBusException as error:
                failure = error
            self.process.join(5)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(5)
        status = self.process.exitcode
        self.process.close()
        self.assertIsNone(failure)
        self.assertEqual(status, 0)

    def test_actual_service_metadata_and_unsupported_mode_with_no_settings_claims(self):
        mouse = RazerMouse('NAGA123')
        metadata = mouse.transport_info
        self.assertEqual((metadata['physical_pid'], metadata['device_pid']), (0x00A4, 0x00E8))
        self.assertEqual(metadata['parent_serial'], 'DOCK123')
        self.assertFalse(metadata['device_mode_control'])
        self.assertFalse(metadata['remapping_supported'])
        for capability in ('dpi', 'poll_rate', 'supported_poll_rates', 'lighting', 'battery'):
            self.assertFalse(mouse.has(capability))
        self.assertFalse(mouse.dedicated_macro)
        misc = dbus.Interface(mouse._dbus, 'razer.device.misc')
        for method, args in ((misc.getDeviceMode, ()), (misc.setDeviceMode, (3, 0)), (misc.setDeviceMode, (0, 0))):
            with self.assertRaises(dbus.DBusException) as raised:
                method(*args)
            self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.NotSupported')

    def test_unknown_preserves_registration_while_down_retires_it(self):
        old = RazerMouse('NAGA123')
        generation = old.transport_info['generation']
        with self.assertRaises(dbus.DBusException):
            self.controller.setState('unknown', 'NAGA123', 1)
        self.assertIn('NAGA123', self.controller.serials())
        with self.assertRaises(dbus.DBusException) as raised:
            _ = old.transport_info
        self.assertEqual(raised.exception.get_dbus_name(), 'org.razer.Error.NotReady')
        self.assertEqual(self.controller.setState('up', 'NAGA123', 1), 'NAGA123')
        self.assertEqual(old.transport_info['generation'], generation)
        self.assertEqual(self.controller.setState('down', 'NAGA123', 1), '')
        self.assertNotIn('NAGA123', self.controller.serials())
        with self.assertRaises(dbus.DBusException):
            _ = old.transport_info
        self.controller.setState('up', 'NAGA123', 2)
        self.assertGreater(RazerMouse('NAGA123').transport_info['generation'], generation)

    def test_serial_replacement_unpublishes_old_object_before_new_child(self):
        old = RazerMouse('NAGA123')
        generation = old.transport_info['generation']
        self.assertEqual(self.controller.setState('up', 'NAGA456', 2), 'NAGA456')
        self.assertNotIn('NAGA123', self.controller.serials())
        with self.assertRaises(dbus.DBusException):
            _ = old.transport_info
        self.assertGreater(RazerMouse('NAGA456').transport_info['generation'], generation)

    def test_glib_dispatch_stays_responsive_while_discovery_worker_waits(self):
        self.controller.holdNext()
        result, errors = [], []

        def refresh():
            bus = dbus.SessionBus(private=True)
            try:
                controller = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                result.append(str(controller.setState('up', 'NAGA123', 1)))
            except BaseException as error:
                errors.append(error)
            finally:
                bus.close()
        worker = threading.Thread(target=refresh)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3), 'Discovery worker did not reach barrier')
            self.assertEqual(self.ready.recv(), 'held')
            self.assertTrue(self.controller.ping(timeout=2))
            self.assertTrue(worker.is_alive())
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, ['NAGA123'])
