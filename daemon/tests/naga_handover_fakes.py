# SPDX-License-Identifier: GPL-2.0-or-later
"""Fake cooperative owners with controlled gates and an ordered ledger.

Fakes record resources, held keys, and ownership so assertions measure
behavior. Inventory is not ownership: routes are physical/ready, published
is the exactly-one live owner (or None), the claim is retained even with
zero owners, and the provisional is never publicly owned until publish.
Synthetic /sys/devices records prove no physical provenance.
"""

import asyncio
import errno

from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_ports import CleanupAck
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_ports import HandoverTicket
from openrazer_daemon.misc.naga_handover_ports import ProvisionalActivation
from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot
from openrazer_daemon.misc.naga_handover_ports import ERR_STALE

STAGED = OSError(errno.EIO, "staged failure")


def make_incarnation():
    """Return a fresh exact opaque provider-incarnation token."""
    return object()


def make_route(transport, serial, generation, incarnation, usb_ancestor):
    """Build a verified route; identity validation still applies."""
    vids = {"wired": (0x1532, 0x00E7), "hyperspeed": (0x1532, 0x00E8)}
    vid, pid = vids[transport]
    return NagaRoute(
        transport=transport,
        vid=vid,
        pid=pid,
        serial=serial,
        generation=generation,
        incarnation=incarnation,
        usb_ancestor=usb_ancestor,
    )


def make_lease(route):
    """Mint a lease with a fresh exact opaque ticket."""
    return OwnershipLease(route=route, ticket=object())


class FakeRemappingOwner:
    """Records fence, output releases, grab stops, and ACKs."""

    def __init__(self, ledger, held_outputs=None, grabs=None):
        self.ledger = ledger
        self.held_outputs = set(held_outputs or ())
        self.grabs = set(grabs if grabs is not None else ("iface-01",))
        self.fenced = False
        self.fence_calls = 0
        self.invalidated = False
        self.cleanup_calls = 0
        self.cleanup_gate = None
        self.cleanup_entered = asyncio.Event()
        self.fail_fence = None
        self.fail_cleanup = None
        self.wrong_ack = False
        self.peer_cancel = False
        self.released = []

    def fence(self):
        """Synchronously stop admission; query-free."""
        self.fence_calls += 1
        if self.fail_fence is not None:
            raise STAGED
        self.fenced = True
        self.ledger.append("fence")

    def invalidate(self):
        """Synchronous query-free invalidation."""
        self.invalidated = True

    async def cleanup(self, ticket, old_lease):
        """Release outputs, stop grabs, return an ACK bound to ticket/lease."""
        self.cleanup_calls += 1
        self.cleanup_entered.set()
        if self.cleanup_gate is not None:
            await self.cleanup_gate.wait()
        if self.peer_cancel:
            raise asyncio.CancelledError()
        if self.fail_cleanup is not None:
            raise STAGED
        for output in sorted(self.held_outputs):
            self.released.append(output)
        self.held_outputs.clear()
        self.ledger.append("outputs-release")
        self.grabs.clear()
        self.ledger.append("grab-stop-ACK")
        if self.wrong_ack:
            return CleanupAck(ticket=HandoverTicket(nonce=object()), lease=old_lease)
        return CleanupAck(ticket=ticket, lease=old_lease)


from daemon.tests.naga_handover_provider_fakes import FakeProviderOwner  # noqa: F401


def wired_pair(serial="SN100001", generation=7):
    """Return deterministic receiver and wired routes sharing one serial."""
    incarnation = make_incarnation()
    receiver = make_route(
        "hyperspeed",
        serial,
        generation,
        incarnation,
        "/sys/devices/pci0000:00/usb1/1-2/1-2.1",
    )
    wired = make_route(
        "wired",
        serial,
        generation,
        incarnation,
        "/sys/devices/pci0000:00/usb1/1-1/1-1.2",
    )
    return receiver, wired, incarnation
