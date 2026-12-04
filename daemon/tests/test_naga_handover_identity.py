# SPDX-License-Identifier: GPL-2.0-or-later
"""Identity and snapshot validation for the wired-preemption candidate."""

import unittest

from openrazer_daemon.misc import naga_handover_identity as ident
from openrazer_daemon.misc.naga_handover_identity import HandoverRejected
from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot


def _token():
    return object()


_MISSING = object()


def _route(transport="wired", serial="SN100001", generation=7, ancestor=None, token=_MISSING):
    vids = {"wired": (0x1532, 0x00E7), "hyperspeed": (0x1532, 0x00E8)}
    vid, pid = vids[transport]
    resolved = _token() if token is _MISSING else token
    return NagaRoute(
        transport=transport,
        vid=vid,
        pid=pid,
        serial=serial,
        generation=generation,
        incarnation=resolved,
        usb_ancestor=ancestor or "/sys/devices/pci0000:00/usb1/1-1/1-1.2",
    )


class PriorityTest(unittest.TestCase):
    def test_priority_order(self):
        self.assertEqual(ident.PRIORITY, ("wired", "mouse_dock_pro", "hyperspeed"))
        self.assertIn("wired", ident.SUPPORTED_TRANSPORTS)
        self.assertNotIn("mouse_dock_pro", ident.SUPPORTED_TRANSPORTS)

    def test_highest(self):
        token = _token()
        recv = _route("hyperspeed", ancestor="/sys/devices/pci0000:00/usb1/1-2/1-2.1", token=token)
        wired = _route("wired", ancestor="/sys/devices/pci0000:00/usb1/1-1/1-1.2", token=token)
        self.assertEqual(ident.highest_priority([recv, wired]), wired)
        self.assertEqual(ident.highest_priority([recv]), recv)


class StrictValidationTest(unittest.TestCase):
    def test_wired_ok(self):
        self.assertEqual(_route("wired").transport, "wired")

    def test_dock_reserved_blocked(self):
        with self.assertRaises(HandoverRejected) as ctx:
            NagaRoute("mouse_dock_pro", 0x1532, 0x00A4, "SN100001", 7, _token(),
                      "/sys/devices/pci0000:00/usb1/1-3")
        self.assertEqual(str(ctx.exception), ident.ERR_UNSUPPORTED)

    def test_unknown_blocked(self):
        with self.assertRaises(HandoverRejected):
            NagaRoute("bluetooth", 0x1532, 0x00E7, "SN100001", 7, _token(),
                      "/sys/devices/pci0000:00/usb1/1-1")

    def test_wrong_pid_rejected(self):
        with self.assertRaises(HandoverRejected):
            NagaRoute("wired", 0x1532, 0x00E8, "SN100001", 7, _token(),
                      "/sys/devices/pci0000:00/usb1/1-1")

    def test_untrustworthy_serial_rejected(self):
        for bad in ("UNKNOWN_153200E8_0000", "sn100001", "SN-1", "A" * 23):
            with self.assertRaises(HandoverRejected) as ctx:
                _route(serial=bad)
            self.assertEqual(str(ctx.exception), ident.ERR_SERIAL)
        with self.assertRaises(HandoverRejected):
            _route(serial="")

    def test_bool_generation_rejected(self):
        with self.assertRaises(HandoverRejected):
            _route(generation=True)
        with self.assertRaises(HandoverRejected):
            _route(generation="7")
        with self.assertRaises(HandoverRejected):
            _route(generation=0)

    def test_exact_incarnation_only(self):
        for bad in (None, "token", 7, True, [], {}, object().__class__):
            with self.assertRaises(HandoverRejected):
                _route(token=bad)
        with self.assertRaises(HandoverRejected):
            _route(token=type("X", (), {})())

    def test_ancestor_canonical(self):
        token = _token()
        good = "/sys/devices/pci0000:00/usb1/1-1/1-1.2"
        self.assertTrue(_route(token=token, ancestor=good))
        for bad in (
            "/sys/devices/virtual/input/input99/1-1.2",
            "/dev/input/event5",
            "/sys/devices/pci0000:00/usb1/../1-1.2",
            "/sys/devices/pci0000:00/usb1/./1-1.2",
            "/sys/devices/pci0000:00/usb1/1-1//1-1.2",
            "/sys/devices/pci0000:00/usb1/1-1/1-1.2/",
            "/sys/devices/pci0000:00/usb1/virtual",
            "/sys/devices/pci0000:00/input0/1-1.2",
            "/sys/devices/pci0000:00/usb1/event5",
            "/sys/devices/pci0000:00/usb1/1-1.2\x00",
            "usb1/1-1.2",
            "/sys/devices/pci0000:00/usb1/nodash",
        ):
            with self.assertRaises(HandoverRejected):
                _route(token=_token(), ancestor=bad)

    def test_repr_hides_sensitive(self):
        text = repr(_route(serial="SN100001"))
        self.assertNotIn("SN100001", text)
        text2 = repr(OwnershipLease(route=_route(), ticket=object()))
        self.assertNotIn("SN100001", text2)

    def test_lease_exact_ticket(self):
        route = _route()
        OwnershipLease(route=route, ticket=object())
        with self.assertRaises(HandoverRejected):
            OwnershipLease(route=route, ticket=11)
        with self.assertRaises(HandoverRejected):
            OwnershipLease(route=route, ticket=True)


class SnapshotTest(unittest.TestCase):
    def _snap(self, incarnation, revision, routes, removals, published, claim):
        return VerifiedSnapshot(
            incarnation=incarnation,
            revision=revision,
            routes=tuple(routes),
            removals=tuple(removals),
            published=published,
            claim=claim,
        )

    def test_valid_single(self):
        token = _token()
        recv = _route("hyperspeed", ancestor="/sys/devices/pci0000:00/usb1/1-2/1-2.1", token=token)
        lease = OwnershipLease(route=recv, ticket=object())
        snap = self._snap(token, 1, [recv], [], lease, recv.serial)
        self.assertIs(snap.published, lease)

    def test_rejects_bad_revision(self):
        token = _token()
        recv = _route("hyperspeed", ancestor="/sys/devices/pci0000:00/usb1/1-2/1-2.1", token=token)
        with self.assertRaises(HandoverRejected):
            self._snap(token, 0, [recv], [], None, recv.serial)
        with self.assertRaises(HandoverRejected):
            self._snap(token, True, [recv], [], None, recv.serial)

    def test_rejects_mixed_serial(self):
        token = _token()
        first = _route("wired", serial="SN100001", token=token)
        second = _route("hyperspeed", serial="SN100002",
                        ancestor="/sys/devices/pci0000:00/usb1/1-2/1-2.1", token=token)
        with self.assertRaises(HandoverRejected):
            self._snap(token, 1, [first, second], [], None, "SN100001")


if __name__ == "__main__":
    unittest.main()
