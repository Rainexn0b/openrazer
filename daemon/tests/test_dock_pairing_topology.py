# SPDX-License-Identifier: GPL-2.0-or-later

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from daemon.tests.dock_pairing_topology_fakes import Inventory, Node
from openrazer_daemon.misc.dock_pairing_topology import PairingTopology
from openrazer_daemon.misc.dock_pairing_types import PairingError


class PairingTopologyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='pairing-topology-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inventory = Inventory(self.root)
        self.topology = self.inventory.topology

    def error(self, code, callback, *args):
        with self.assertRaises(PairingError) as raised:
            callback(*args)
        self.assertEqual(raised.exception.code, code)

    def test_allocation_is_io_free_and_has_no_default_live_context(self):
        with patch('os.stat', side_effect=AssertionError('Allocation scan')):
            PairingTopology(self.inventory.context)
        self.assertEqual(self.inventory.calls, [])
        with self.assertRaises(ValueError):
            PairingTopology(None)

    def test_exact_control_notification_and_usb_ancestor_are_pinned_together(self):
        record = self.topology.capture()
        self.assertEqual(record.device_id, self.inventory.control.sys_name)
        self.assertNotIn(str(self.root), repr(record))
        pins = tuple(os.open(path, os.O_RDONLY | os.O_DIRECTORY) for path in record.paths)
        try:
            self.assertTrue(self.topology.check(record, pins))
            self.error('InvalidArgument', self.topology.check, record, list(pins))
            self.error('StaleRegistration', self.topology.check, record, (pins[0], pins[0], pins[2]))
        finally:
            for pin in pins:
                os.close(pin)

    def test_wired_receiver_or_multiple_docks_are_conflicts_without_hid_or_event_reads(self):
        for pid in (b'00e7', b'00e8', b'00a4'):
            extra = Node(self.root / pid.decode(), 'usb', 'usb_device', idVendor=b'1532', idProduct=pid)
            self.inventory.devices.append(extra)
            self.inventory.calls.clear()
            self.error('Conflict', self.topology.capture)
            self.assertEqual(self.inventory.calls, [{'subsystem': 'usb', 'DEVTYPE': 'usb_device'}])
            self.inventory.devices.remove(extra)

    def test_names_without_physical_ancestry_cannot_supply_missing_notification(self):
        self.inventory.notification.parent = None
        self.error('NotReady', self.topology.capture)
        self.inventory.notification.parent = self.inventory.control_interface
        self.error('NotReady', self.topology.capture)

    def test_wrong_protocol_driver_endpoint_count_and_uninitialized_nodes_fail_closed(self):
        for node, name, bad in ((self.inventory.control_interface.attributes, 'bInterfaceProtocol', b'01'),
                                (self.inventory.notification_interface.attributes, 'bNumEndpoints', b'02'),
                                (self.inventory.endpoint.attributes, 'bEndpointAddress', b'81'),
                                (self.inventory.endpoint.attributes, 'bmAttributes', b'02'),
                                (self.inventory.usb.attributes, 'idVendor', b'1532\n')):
            old = node[name]
            node[name] = bad
            self.error('NotReady', self.topology.capture)
            node[name] = old
        self.inventory.notification.driver = 'hid-generic'
        self.error('NotReady', self.topology.capture)
        self.inventory.notification.driver = 'razeraccessory'
        self.inventory.usb.is_initialized = False
        self.error('NotReady', self.topology.capture)

    def test_duplicate_control_and_changed_or_reused_paths_never_adopt_replacement(self):
        record = self.topology.capture()
        duplicate = Node(Path(self.inventory.control_interface.sys_path) / '0003:1532:00A4.0003', 'hid', parent=self.inventory.control_interface)
        self.inventory.devices.append(duplicate)
        self.error('NotReady', self.topology.capture)
        self.inventory.devices.remove(duplicate)
        pins = tuple(os.open(path, os.O_RDONLY | os.O_DIRECTORY) for path in record.paths)
        try:
            old = Path(self.inventory.notification.sys_path)
            old.rename(old.with_name('retired'))
            old.mkdir()
            self.error('StaleRegistration', self.topology.check, record, pins)
        finally:
            for pin in pins:
                os.close(pin)

    def test_missing_or_malformed_inventory_never_becomes_safe(self):
        self.inventory.devices = []
        self.error('NotReady', self.topology.capture)
        self.inventory.context.list_devices = lambda **_filters: (_ for _ in ()).throw(OSError('PRIVATE /path'))
        self.error('NotReady', self.topology.capture)
