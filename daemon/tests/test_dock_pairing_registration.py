# SPDX-License-Identifier: GPL-2.0-or-later

import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from daemon.tests.dock_pairing_fakes import IDLE, RESULTS, VERIFIED, barrier
from daemon.tests.dock_pairing_registration_fakes import RegisteredDock
from daemon.tests.dock_pairing_topology_fakes import Node
from openrazer_daemon.hardware import get_device_classes
from openrazer_daemon.hardware.device_base import RazerDevice
from openrazer_daemon.misc.dock_pairing_registration import PairingDockRegistration
from openrazer_daemon.misc.dock_pairing_types import PairingError


class PairingRegistrationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pairing-registration-')
        self.addCleanup(temporary.cleanup)
        self.dock = RegisteredDock(self, temporary.name)
        self.registration = self.dock.registration
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.assertTrue(self.registration.close())
        self.assertEqual(self.dock.state.claims, {})
        self.assertEqual(self.dock.state.quarantined, {})
        self.assertEqual(len(self.dock.collection), 0)
        self.assertEqual(self.dock.publication.exports, {})
        if self.dock.io is not None:
            self.assertEqual(list(self.dock.io.script), [])

    def error(self, code, callback, *args):
        with self.assertRaises(PairingError) as raised:
            callback(*args)
        self.assertEqual(raised.exception.code, code)

    def test_allocation_requires_explicit_owners_and_never_scans(self):
        with patch('os.open', side_effect=AssertionError('Allocation I/O')):
            PairingDockRegistration(self.dock.state, self.dock.collection, self.dock.epoch, self.dock.inventory.topology, self.dock.publication)
        with self.assertRaises(ValueError):
            PairingDockRegistration(self.dock.state, self.dock.collection, self.dock.epoch, None, self.dock.publication)
        self.assertEqual(self.dock.inventory.calls, [])

    def test_setup_is_pairing_only_no_legacy_constructor_mode_settings_or_child_verifier(self):
        profiles = list(get_device_classes())
        with patch.object(RazerDevice, '__init__', side_effect=AssertionError('Legacy startup')), patch('builtins.open', side_effect=AssertionError('Legacy file I/O')):
            identity = self.dock.execute()
        service = self.dock.service
        self.assertEqual(len(self.dock.collection), 1)
        self.assertIs(self.dock.collection[identity.serial].identity, identity)
        self.assertFalse(isinstance(service, RazerDevice))
        for name in ('setBrightness', 'getBrightness', 'setDeviceMode', 'getDeviceMode', 'getDPI', 'getPollRate', 'readSetting', 'restoreSetting'):
            self.assertFalse(hasattr(service, name), name)
        self.assertEqual(list(get_device_classes()), profiles)
        self.assertEqual(self.registration.owner.snapshot().phase, 'uninitialized')
        self.assertEqual(self.dock.io.calls, [])
        self.assertEqual(self.dock.state.claims, {'DOCK123': self.dock.epoch})

    def test_serial_and_physical_path_cannot_be_reconstructed_or_replaced(self):
        for value in (b'', b'DOCK123', b'lowercase\n', b'UNKNOWN_BAD\n', b'A' * 23 + b'\n'):
            with tempfile.TemporaryDirectory(prefix='pairing-invalid-') as temporary:
                dock = RegisteredDock(self, temporary)
                (dock.path / 'device_serial').write_bytes(value)
                self.error('NotReady', dock.registration.execute)
                self.assertTrue(dock.registration.close())
                self.assertEqual(dock.state.claims, {})
        self.registration.epoch.sys_path = str(self.dock.path.parent)
        self.error('StaleRegistration', self.registration.execute)

    def test_existing_registration_or_claim_is_a_conflict_before_inventory_or_io(self):
        self.dock.collection.add('foreign', 'OTHER123', Mock())
        self.error('Conflict', self.registration.execute)
        self.assertEqual(self.dock.inventory.calls, [])
        self.assertEqual(self.dock.collection.serials(), ['OTHER123'])
        del self.dock.collection['foreign']

    def test_direct_usb_transport_blocks_registration_without_opening_serial(self):
        inventory = self.dock.inventory
        inventory.devices.append(Node(Path(inventory.usb.sys_path).parent / 'receiver', 'usb', 'usb_device', idVendor=b'1532', idProduct=b'00e8'))
        with patch('os.open', side_effect=AssertionError('Conflict must precede pins/serial')):
            self.error('Conflict', self.registration.execute)

    def test_missing_or_symlink_kernel_api_is_not_advertised_and_precedes_serial_queries(self):
        for name in ('pairing_state', 'pairing_scan', 'pairing_select', 'pairing_reconcile'):
            with tempfile.TemporaryDirectory(prefix='pairing-missing-api-') as temporary:
                dock = RegisteredDock(self, temporary)
                (dock.path / name).unlink()
                with patch.object(dock.registration, '_serial', side_effect=AssertionError('Unsupported kernel must precede serial I/O')):
                    self.error('NotSupported', dock.registration.execute)
                self.assertTrue(dock.registration.close())
                self.assertEqual(dock.publication.exports, {})
        path = self.dock.path / 'pairing_state'
        path.unlink()
        path.symlink_to(self.dock.path / 'device_serial')
        self.error('NotSupported', self.registration.execute)

    def test_current_requires_exact_record_claim_epoch_and_service(self):
        identity = self.dock.execute()
        self.assertTrue(self.registration.current())
        with self.dock.state.lock:
            self.dock.state.claims['DOCK123'] = object()
        self.assertFalse(self.registration.current())
        self.error('StaleRegistration', self.registration._control.state)
        self.dock.state.claims['DOCK123'] = self.dock.epoch
        self.assertTrue(self.registration.current())
        self.assertIs(self.registration.identity, identity)

    def test_close_is_query_free_and_releases_all_pins_after_unpublication(self):
        self.dock.execute()
        pins = (*self.registration._pins, self.registration._io._directory)
        self.assertEqual(len(pins), 4)
        with patch('os.open', side_effect=AssertionError('Cleanup query')), patch.object(self.dock.inventory.topology, 'capture', side_effect=AssertionError('Cleanup inventory')):
            self.assertTrue(self.registration.close())
            self.assertTrue(self.registration.close())
        for descriptor in pins:
            with self.assertRaises(OSError):
                os.fstat(descriptor)

    def test_retirement_fences_blocked_work_and_keeps_pins_and_export_until_worker_drains(self):
        self.dock.execute()
        entered, release, hold = barrier()
        self.addCleanup(release.set)
        self.dock.io.step('read', 'pairing_state', lambda _: (hold(), IDLE)[1])
        future = self.registration.owner.refresh(*self.dock.args())
        self.assertTrue(entered.wait(2))
        pins = self.registration._pins
        self.registration.retire()
        closed, errors = threading.Event(), []

        def close():
            try:
                self.registration.close()
                closed.set()
            except BaseException as error:
                errors.append(error)

        closer = threading.Thread(target=close)
        closer.start()
        self.assertFalse(closed.wait(0.05))
        for descriptor in pins:
            os.fstat(descriptor)
        self.assertEqual(len(self.dock.publication.exports), 1)
        release.set()
        self.error('Uncertain', self.dock.finish_owner, future)
        closer.join(3)
        self.assertFalse(closer.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(errors, [])

    def test_topology_change_during_dispatch_suppresses_verified_success(self):
        self.dock.execute()
        self.dock.io.step('read', 'pairing_state', IDLE)
        self.dock.finish_owner(self.registration.owner.refresh(*self.dock.args()))
        self.dock.io.step('write', 'pairing_scan', b'1:17:23\n')
        self.dock.io.step('read', 'pairing_state', RESULTS)
        self.dock.finish_owner(self.registration.owner.scan(*self.dock.args(), True))

        def attach(_payload):
            inventory = self.dock.inventory
            inventory.devices.append(Node(Path(inventory.usb.sys_path).parent / 'wired', 'usb', 'usb_device', idVendor=b'1532', idProduct=b'00e7'))

        self.dock.io.step('write', 'pairing_select', attach)
        self.dock.io.step('read', 'pairing_state', VERIFIED)
        self.error('Uncertain', self.dock.finish_owner, self.registration.owner.pair(*self.dock.args(), 0xe8, True))
        self.assertEqual(self.registration.owner.snapshot().serial, '')

    def test_setup_publication_failure_rolls_back_query_free_and_preserves_primary(self):
        with patch.object(self.dock.publication, 'publish', side_effect=RuntimeError('Synthetic publication failure')):
            with self.assertRaisesRegex(RuntimeError, 'Synthetic publication failure'):
                self.registration.execute()
        self.assertEqual(self.registration._pins, ())
        self.assertEqual(self.dock.state.claims, {})
