# SPDX-License-Identifier: GPL-2.0-or-later
"""Candidate handover: priority, exact lease, removal evidence, terminal ACK."""

import asyncio
import unittest

from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_ports import HandoverBlocked
from openrazer_daemon.misc.naga_handover_ports import HandoverQuarantined
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_candidate import NagaHandoverCandidate
from daemon.tests.naga_handover_fakes import FakeProviderOwner
from daemon.tests.naga_handover_fakes import FakeRemappingOwner
from daemon.tests.naga_handover_fakes import make_lease
from daemon.tests.naga_handover_fakes import make_route
from daemon.tests.naga_handover_fakes import wired_pair

EXPECTED = ["fence", "outputs-release", "grab-stop-ACK", "provider-drain",
            "retire-unpublish", "target-reverify", "single-activate", "publish"]
ANCESTORS = {"wired": "/sys/devices/pci0000:00/usb1/1-1/1-1.2",
             "hyperspeed": "/sys/devices/pci0000:00/usb1/1-2/1-2.1"}


def _world(*, serial="SN100001", gen=7, rev=2, routes=("hyperspeed", "wired"),
           removals=(), published="hyperspeed", held=("LEFTALT",)):
    ledger = []
    receiver, wired, incarnation = wired_pair(serial, gen)
    by_kind = {"hyperspeed": receiver, "wired": wired}
    route_list = [by_kind[kind] for kind in routes]
    removal_list = [by_kind[kind] for kind in removals]
    if published is None:
        lease = None
    else:
        lease = make_lease(by_kind[published])
    remapping = FakeRemappingOwner(ledger, held_outputs=set(held))
    provider = FakeProviderOwner(ledger, incarnation=incarnation, revision=rev,
                                 routes=tuple(route_list), removals=tuple(removal_list),
                                 published=lease, claim=serial)
    candidate = NagaHandoverCandidate(current=lease, remapping=remapping, provider=provider)
    return ledger, remapping, provider, candidate, by_kind, incarnation


class CounterexampleTest(unittest.IsolatedAsyncioTestCase):
    async def test_1_current_none_picks_wired(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed", "wired"), published=None, held=())
        with self.assertRaises(HandoverBlocked):
            await asyncio.wait_for(candidate.request_handover(kinds["hyperspeed"]), timeout=2)
        self.assertEqual(ledger, [])
        proof = await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
        self.assertEqual(proof.lease.route, kinds["wired"])
        self.assertEqual(ledger, EXPECTED)
        self.assertIs(provider.published, proof.lease)

    async def test_2_stale_fastpath_no_noop(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(published="hyperspeed")
        old_lease = candidate.current_lease
        old_route = old_lease.route
        new_incarnation = object()
        new_recv = make_route("hyperspeed", old_route.serial, old_route.generation,
                              new_incarnation, ANCESTORS["hyperspeed"])
        provider._incarnation = new_incarnation
        provider._revision = 8
        provider._routes = (new_recv,)
        provider._removals = ()
        provider._published = None
        with self.assertRaises((HandoverStale, HandoverBlocked)):
            await asyncio.wait_for(candidate.request_handover(old_route), timeout=2)
        self.assertEqual(ledger, [])
        self.assertEqual(provider.publish_calls, 0)

    async def test_3_no_unsafe_removal_api(self):
        _, _, _, candidate, _, _ = _world()
        self.assertFalse(hasattr(candidate, "note_verified_removal"))

    async def test_3_unknown_wired_blocks_fallback(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed",), removals=(), published="wired", held=("left_alt",))
        with self.assertRaises(HandoverBlocked):
            await asyncio.wait_for(candidate.request_handover(kinds["hyperspeed"]), timeout=2)
        self.assertEqual(ledger, [])
        self.assertEqual(remapping.cleanup_calls, 0)
        self.assertEqual(remapping.held_outputs, {"left_alt"})

    async def test_3_verified_removal_runs_cleanup(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed",), removals=("wired",), published="wired",
            held=("left_alt",), rev=3)
        proof = await asyncio.wait_for(candidate.request_handover(kinds["hyperspeed"]), timeout=2)
        self.assertEqual(proof.lease.route.transport, "hyperspeed")
        self.assertEqual(ledger, EXPECTED)
        self.assertEqual(remapping.held_outputs, set())
        self.assertEqual(remapping.grabs, set())
        self.assertEqual(provider.claim, "SN100001")

    async def test_4_wrong_ack_terminal(self):
        ledger, remapping, provider, candidate, kinds, _ = _world()
        remapping.wrong_ack = True
        with self.assertRaises(HandoverQuarantined):
            await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
        self.assertTrue(candidate.quarantined)
        self.assertEqual(provider.publish_calls, 0)
        calls = remapping.cleanup_calls
        with self.assertRaises(HandoverQuarantined):
            await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
        self.assertEqual(remapping.cleanup_calls, calls)
        self.assertEqual(provider.provisional_calls, 0)


class SelectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_target_not_in_snapshot_blocked(self):
        ledger, remapping, provider, candidate, kinds, incarnation = _world(
            routes=("hyperspeed",), published="hyperspeed", held=())
        unknown = make_route("wired", "SN100001", 7, incarnation,
                             "/sys/devices/pci0000:00/usb1/1-9/1-9.3")
        with self.assertRaises(HandoverBlocked):
            await asyncio.wait_for(candidate.request_handover(unknown), timeout=2)
        self.assertEqual(ledger, [])

    async def test_superseded_lease_stale(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed",), published="hyperspeed", held=())
        route = kinds["hyperspeed"]
        fresh = make_lease(route)
        provider._published = fresh
        with self.assertRaises(HandoverStale):
            await asyncio.wait_for(candidate.request_handover(route), timeout=2)
        self.assertEqual(ledger, [])

    async def test_same_noop_valid(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed",), published="hyperspeed", held=())
        proof = await asyncio.wait_for(candidate.request_handover(kinds["hyperspeed"]), timeout=2)
        self.assertIs(proof.lease, candidate.current_lease)
        self.assertEqual(ledger, [])

    async def test_receiver_to_wired_preempts(self):
        ledger, remapping, provider, candidate, kinds, _ = _world()
        proof = await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
        self.assertEqual(proof.lease.route, kinds["wired"])
        self.assertEqual(ledger, EXPECTED)
        self.assertIs(provider.published, proof.lease)
        self.assertEqual(provider.claim, "SN100001")

    async def test_wired_held_blocks_receiver(self):
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("hyperspeed", "wired"), published="wired", held=())
        with self.assertRaises(HandoverBlocked):
            await asyncio.wait_for(candidate.request_handover(kinds["hyperspeed"]), timeout=2)
        self.assertEqual(ledger, [])


if __name__ == "__main__":
    unittest.main()
