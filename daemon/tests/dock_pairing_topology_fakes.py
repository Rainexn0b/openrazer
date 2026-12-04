# SPDX-License-Identifier: GPL-2.0-or-later

"""Synthetic pyudev-like records with temporary directories, no sysfs access."""

from pathlib import Path
from types import SimpleNamespace

from openrazer_daemon.misc.dock_pairing_topology import PairingTopology


class Node:
    def __init__(self, path, subsystem, device_type=None, parent=None, **attributes):
        self.sys_path, self.sys_name = str(path), path.name
        self.subsystem, self.device_type, self.parent = subsystem, device_type, parent
        self.attributes = attributes
        self.children = []
        if parent is not None:
            parent.children.append(self)
        self.is_initialized = True
        self.driver = 'razeraccessory' if subsystem == 'hid' else None
        path.mkdir(parents=True, exist_ok=True)

    def find_parent(self, subsystem, device_type=None):
        node = self.parent
        while node is not None:
            if node.subsystem == subsystem and node.device_type == device_type:
                return node
            node = node.parent
        return None


class Inventory:
    def __init__(self, path):
        root = Path(path)
        self.usb = Node(root / 'usb-dock', 'usb', 'usb_device', idVendor=b'1532', idProduct=b'00a4')
        self.control_interface = Node(root / 'usb-dock' / 'if0', 'usb', 'usb_interface', self.usb,
                                      bInterfaceNumber=b'00', bInterfaceProtocol=b'02')
        self.notification_interface = Node(root / 'usb-dock' / 'if1', 'usb', 'usb_interface', self.usb,
                                           bInterfaceNumber=b'01', bNumEndpoints=b'01')
        self.endpoint = Node(root / 'usb-dock' / 'if1' / 'ep_82', 'usb', 'usb_endpoint', self.notification_interface,
                             bEndpointAddress=b'82', bmAttributes=b'03')
        self.control = Node(Path(self.control_interface.sys_path) / '0003:1532:00A4.0001', 'hid', parent=self.control_interface)
        self.notification = Node(Path(self.notification_interface.sys_path) / '0003:1532:00A4.0002', 'hid', parent=self.notification_interface)
        self.devices = [self.usb, self.control, self.notification]
        self.calls = []
        self.context = SimpleNamespace(list_devices=self.list_devices)
        self.topology = PairingTopology(self.context)

    def list_devices(self, **filters):
        self.calls.append(filters)
        return [node for node in self.devices if node.subsystem == filters['subsystem']
                and ('DEVTYPE' not in filters or node.device_type == filters['DEVTYPE'])]
