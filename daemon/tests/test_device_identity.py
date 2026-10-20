# SPDX-License-Identifier: GPL-2.0-or-later

from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import Mock

from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.device_identity import DeviceIdentity, DeviceRoute


class DeviceIdentityTest(unittest.TestCase):
    def setUp(self):
        self.collection = DeviceCollection()
        self.device_id = '0003:1532:00E8.0001'

    def register(self, serial='NAGA'):
        self.collection.add(self.device_id, serial, Mock())
        return self.collection[self.device_id].identity

    def test_direct_registration_has_immutable_identity_without_a_child_route(self):
        identity = self.register()
        self.assertEqual(identity.route, DeviceRoute(self.device_id, self.device_id))
        self.assertEqual(identity.serial, 'NAGA')
        self.assertEqual(identity.generation, 1)
        self.assertTrue(self.collection.is_current(identity))
        with self.assertRaises(FrozenInstanceError):
            identity.serial = 'OTHER'
        with self.assertRaises(FrozenInstanceError):
            identity.route.slot = 1

    def test_replug_with_same_serial_retires_previous_generation(self):
        first = self.register()
        self.collection.remove(self.device_id)
        self.assertFalse(self.collection.is_current(first))
        second = self.register()
        self.assertGreater(second.generation, first.generation)
        self.assertFalse(self.collection.is_current(first))
        self.assertTrue(self.collection.is_current(second))

    def test_serial_removal_also_retires_identity(self):
        identity = self.register()
        self.collection.remove(identity.serial)
        self.assertFalse(self.collection.is_current(identity))

    def test_equal_record_or_other_collection_cannot_authorize_current_work(self):
        identity = self.register()
        copy = DeviceIdentity(identity.route, identity.serial, identity.generation)
        self.assertEqual(copy, identity)
        self.assertFalse(self.collection.is_current(copy))
        other = DeviceCollection()
        other.add(self.device_id, 'NAGA', Mock())
        self.assertEqual(other[self.device_id].identity, identity)
        self.assertFalse(other.is_current(identity))

    def test_logical_route_preserves_physical_parent_and_independent_generation(self):
        # Records can describe children, but do not register a hardware profile
        # or enable discovery. The real dock lifecycle is a separate phase.
        dock_id = '0003:1532:00A4.0001'
        self.collection.add(dock_id, 'DOCK', Mock())
        parent = self.collection[dock_id].identity
        child_id = dock_id + '/slot1'
        route = DeviceRoute(child_id, dock_id, parent_serial='DOCK', slot=1)
        self.collection.add(child_id, 'NAGA', Mock(), route=route)
        child = self.collection[child_id].identity
        self.assertEqual(child.route.physical_id, parent.route.physical_id)
        self.assertEqual(child.route.parent_serial, parent.serial)
        self.assertNotEqual(child.generation, parent.generation)
        self.collection.remove(child_id)
        self.assertTrue(self.collection.is_current(parent))
        self.assertFalse(self.collection.is_current(child))

    def test_invalid_routes_cannot_be_registered(self):
        for args in (('', ''), ('child', 'parent'), ('id', 'id', None, 1),
                     ('child', 'parent', '', 1), ('child', 'parent', 'DOCK', 0),
                     ('child', 'parent', 'DOCK', 256), ('id', 'id', 'DOCK', 1),
                     ('child', 'parent', 'DOCK', True), ('child', 'parent', 'DOCK', '1'),
                     ('child', 'parent', 1, 1), (123, 123)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                DeviceRoute(*args)
        with self.assertRaises(ValueError):
            self.collection.add(self.device_id, 'NAGA', Mock(), route=DeviceRoute('other', 'other'))
        self.assertEqual(len(self.collection), 0)

    def test_duplicate_id_or_serial_cannot_overwrite_an_owner(self):
        identity = self.register()
        for device_id, serial in ((self.device_id, 'OTHER'), ('other', identity.serial)):
            with self.subTest(device_id=device_id, serial=serial), self.assertRaises(ValueError):
                self.collection.add(device_id, serial, Mock())
        self.assertTrue(self.collection.is_current(identity))
        self.assertEqual(len(self.collection), 1)

    def test_iteration_uses_a_snapshot_during_concurrent_membership_changes(self):
        self.register()
        iterator = iter(self.collection)
        self.collection.remove(self.device_id)
        self.collection.add('other', 'OTHER', Mock())
        self.assertEqual([device.serial for device in iterator], ['NAGA'])
