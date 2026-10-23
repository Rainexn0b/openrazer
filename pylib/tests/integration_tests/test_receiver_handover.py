# SPDX-License-Identifier: GPL-2.0-or-later

"""Opt-in receiver test service, not a retrofit/enrollment of a physical profile."""

import threading
import unittest

import dbus
import dbus.service

from openrazer.client.devices.mice import RazerMouse
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.misc.device_lifecycle import ConstructionResources
from openrazer_daemon.misc.receiver_handover import CooperativeReceiver, ReceiverOperations
from openrazer_daemon.misc.transport import naga_transport_info_dbus
from pylib.tests.integration_tests import test_dock_lifecycle as lifecycle_harness


RECEIVER = '0003:1532:00E8.0002'


class CooperativeBusReceiver(DBusService):
    def __init__(self, fixture):
        self.fixture = fixture
        self.identity = None
        self.operations = ReceiverOperations(fixture.state)
        self._defer_dbus_registration = True
        super().__init__('/org/razer/device/NAGA123')

    def register_parent(self, parent):
        self.identity = parent.identity

    def _value(self, value):
        # All admitted work of this opt-in test service uses the fence. Real
        # legacy dispatch/background owners are deliberately not enrolled here.
        try:
            with self.operations.operation():
                return value
        except OSError as error:
            raise dbus.DBusException(str(error), name='org.razer.Error.NotReady') from error

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceName(self):
        return self._value('Cooperative receiver test service')

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceType(self):
        return self._value('mouse')

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDriverVersion(self):
        return self._value('test')

    @dbus.service.method('razer.device.misc', out_signature='ai')
    def getVidPid(self):
        return self._value([0x1532, 0x00E8])

    @dbus.service.method('razer.device.misc', out_signature='b')
    def hasMatrix(self):
        return self._value(False)

    @dbus.service.method('razer.device.misc', out_signature='a{sv}')
    def getTransportInfo(self):
        with self.operations.operation():
            return naga_transport_info_dbus(self.identity, 0x1532, 0x00E8, 0x00E8)


class HandoverFixture(lifecycle_harness.LifecycleFixture):
    def bootstrap(self):
        from types import SimpleNamespace
        self.receiver_service = CooperativeBusReceiver(self)
        with self.state.lock:
            epoch = self.state.observe(SimpleNamespace(sys_name=RECEIVER, sys_path='/fake/receiver'))
            self.state.reserve_serial(epoch, 'NAGA123', self.collection)
            self.collection.add(RECEIVER, 'NAGA123', self.receiver_service)
            epoch.published = True
            self.receiver = CooperativeReceiver(self.state, self.collection, self.receiver_service.identity, epoch,
                                                self.receiver_service, self.receiver_service.operations, ConstructionResources())
        self.receiver_service._publish_dbus()
        original = self.receiver_service.operations.retire

        def retire():
            original()
            self.ready.send('source-retired')
        self.receiver_service.operations.retire = retire
        self.source_worker = None

    @dbus.service.method('test.fixture', out_signature='s', async_callbacks=('reply', 'failure'))
    def handover(self, reply, failure):
        def done(completed):
            try:
                result, error = completed.result(), None
            except Exception as caught:
                result, error = None, str(caught)

            def emit():
                if error is None:
                    reply(result.serial)
                else:
                    failure(dbus.DBusException(error, name='org.razer.Error.Unavailable'))
                return False
            self.idle_add(emit)
        self.manager.handover(self.parent, self.root, self.receiver).add_done_callback(done)

    @dbus.service.method('test.fixture')
    def holdSource(self):
        self.release.clear()

        def work():
            with self.receiver_service.operations.operation():
                self.ready.send('source-held')
                if not self.release.wait(5):
                    raise RuntimeError('Missing source work release')
        self.source_worker = threading.Thread(target=work)
        self.source_worker.start()

    @dbus.service.method('test.fixture', out_signature='b')
    def surrendered(self):
        with self.state.lock:
            return not self.collection.is_current(self.receiver.identity)

    @dbus.service.method('test.fixture')
    def quit(self):
        self.release.set()
        if self.source_worker is not None:
            self.source_worker.join(3)
            if self.source_worker.is_alive():
                raise RuntimeError('Source worker did not drain')
        if not self.receiver._retired:
            self.receiver.begin('NAGA123')
        with self.state.gate(RECEIVER):
            if not self.receiver.drain():
                raise RuntimeError('Source cleanup remains quarantined')
            self.receiver.release()
        self.loop.quit()


class ReceiverHandoverBusTest(unittest.TestCase):
    FIXTURE = HandoverFixture
    setUp = lifecycle_harness.DockLifecycleBusTest.setUp
    stop_fixture = lifecycle_harness.DockLifecycleBusTest.stop_fixture
    controller: object
    ready: object

    def test_real_object_path_transfers_after_surrender_without_pid_disguise(self):
        old = RazerMouse('NAGA123')
        before = old.transport_info
        self.assertEqual(before['transport'], 'hyperspeed')
        self.assertEqual(before['physical_pid'], 0x00E8)
        self.assertEqual(self.controller.handover(), 'NAGA123')
        # The bus owner and object path are the same: old clients must not use
        # their cached receiver VID/PID/capabilities to authorize the new route.
        with self.assertRaises(ValueError):
            _ = old.transport_info
        new = RazerMouse('NAGA123')
        after = new.transport_info
        self.assertEqual(after['physical_pid'], 0x00A4)
        self.assertEqual(after['device_pid'], 0x00E8)
        self.assertGreater(after['generation'], before['generation'])
        self.assertEqual(after['transport'], 'mouse_dock_pro')
        self.assertFalse(after['device_mode_control'])
        self.assertFalse(new.has('poll_rate'))
        self.assertEqual(sorted(str(serial) for serial in self.controller.serials()), ['DOCK123', 'NAGA123'])

    def test_slow_source_operation_does_not_block_dispatch_or_publish_a_duplicate(self):
        self.controller.holdSource()
        self.assertTrue(self.ready.poll(3))
        self.assertEqual(self.ready.recv(), 'source-held')
        result, errors = [], []

        def transfer():
            bus = dbus.SessionBus(private=True)
            try:
                control = dbus.Interface(bus.get_object('org.razer', '/test/dock'), 'test.fixture')
                result.append(str(control.handover()))
            except BaseException as error:
                errors.append(error)
            finally:
                bus.close()
        worker = threading.Thread(target=transfer)
        worker.start()
        try:
            self.assertTrue(self.ready.poll(3))
            self.assertEqual(self.ready.recv(), 'source-retired')
            self.assertTrue(self.controller.ping(timeout=2))
            self.assertTrue(self.controller.surrendered())
            self.assertNotIn('NAGA123', self.controller.serials())
            self.assertTrue(worker.is_alive())
        finally:
            self.controller.releaseWorker()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result, ['NAGA123'])
        self.assertEqual(RazerMouse('NAGA123').transport_info['transport'], 'mouse_dock_pro')
