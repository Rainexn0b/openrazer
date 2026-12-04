# SPDX-License-Identifier: GPL-2.0-or-later
"""Failure barriers: quarantine, exclusive publication, topology gates."""

import asyncio
import traceback
import unittest

from openrazer_daemon.misc.naga_handover_ports import HandoverBlocked
from openrazer_daemon.misc.naga_handover_ports import HandoverQuarantined
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_candidate import NagaHandoverCandidate
from daemon.tests.naga_handover_fakes import FakeProviderOwner
from daemon.tests.naga_handover_fakes import FakeRemappingOwner
from daemon.tests.naga_handover_fakes import STAGED
from daemon.tests.naga_handover_fakes import make_lease
from daemon.tests.naga_handover_fakes import make_route
from daemon.tests.naga_handover_fakes import wired_pair

ANCESTORS = {"wired": "/sys/devices/pci0000:00/usb1/1-1/1-1.2",
             "hyperspeed": "/sys/devices/pci0000:00/usb1/1-2/1-2.1"}


def _world(*, serial="SN100001", gen=7, rev=2, routes=("hyperspeed", "wired"),
           removals=(), published="hyperspeed", held=()):
    ledger = []
    receiver, wired, incarnation = wired_pair(serial, gen)
    by_kind = {"hyperspeed": receiver, "wired": wired}
    lease = None if published is None else make_lease(by_kind[published])
    remapping = FakeRemappingOwner(ledger, held_outputs=set(held))
    provider = FakeProviderOwner(ledger, incarnation=incarnation, revision=rev,
                                 routes=tuple(by_kind[k] for k in routes),
                                 removals=tuple(by_kind[k] for k in removals),
                                 published=lease, claim=serial)
    candidate = NagaHandoverCandidate(current=lease, remapping=remapping, provider=provider)
    return ledger, remapping, provider, candidate, by_kind, incarnation


def _start_capture():
    loop = asyncio.get_running_loop()
    records = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: records.append(ctx))
    return loop, records, old


async def _finish(candidate, remapping, provider, tasks, loop, old):
    try:
        for gate in (remapping.cleanup_gate, provider.drain_gate, provider.provisional_gate):
            if gate is not None:
                try:
                    gate.set()
                except Exception:
                    pass
        for task in tasks:
            if task is None:
                continue
            if not task.done():
                task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2)
            except BaseException:
                pass
        try:
            await asyncio.wait_for(candidate.join(), timeout=2)
        except BaseException:
            pass
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    finally:
        try:
            loop.set_exception_handler(old)
        except Exception:
            pass


class BarrierTest(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_failure_terminal(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        remapping.fail_cleanup = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertTrue(candidate.quarantined)
            self.assertEqual(provider.publish_calls, 0)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
            with self.assertRaises(HandoverQuarantined) as c2:
                await asyncio.wait_for(candidate.aclose(), timeout=2)
            self.assertIs(first, c2.exception)
            self.assertEqual(provider.provisional_calls, 0)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_fence_failure_still_cleans_then_terminal(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.fail_fence = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(remapping.cleanup_calls, 1)
            self.assertEqual(remapping.held_outputs, set())
            self.assertEqual(provider.publish_calls, 0)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_retire_failure_no_activate(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.fail_retire = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(provider.provisional_calls, 0)
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNotNone(provider.published)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_drain_failure_no_publish(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.fail_drain = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(provider.provisional_calls, 0)
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNotNone(provider.published)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_provisional_failure_no_publish(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.fail_provisional = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(provider.provisional_calls, 1)
            self.assertEqual(provider.publish_calls, 0)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_wrong_provisional_terminal(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.wrong_provisional = True
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(provider.publish_calls, 0)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
            with self.assertRaises(HandoverQuarantined) as c2:
                await asyncio.wait_for(candidate.aclose(), timeout=2)
            self.assertIs(first, c2.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_wrong_lease_terminal(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.wrong_lease = True
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertIsNone(provider.published)
            self.assertEqual(provider.claim, "SN100001")
            self.assertEqual(provider.publish_calls, 1)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_same_connection_new_registration(self):
        loop, records, old = _start_capture()
        ledger = []
        receiver, wired, incarnation = wired_pair("SN100001", 7)
        new_recv = make_route("hyperspeed", "SN100001", 8, incarnation, ANCESTORS["hyperspeed"])
        old_lease = make_lease(receiver)
        remapping = FakeRemappingOwner(ledger)
        provider = FakeProviderOwner(ledger, incarnation=incarnation, revision=4,
                                     routes=(new_recv,), removals=(receiver,),
                                     published=old_lease, claim="SN100001")
        candidate = NagaHandoverCandidate(current=old_lease, remapping=remapping, provider=provider)
        try:
            proof = await asyncio.wait_for(candidate.request_handover(new_recv), timeout=2)
            self.assertEqual(proof.lease.route.generation, 8)
            with self.assertRaises(HandoverBlocked):
                await asyncio.wait_for(candidate.request_handover(receiver), timeout=2)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_topology_change_suppresses_publish(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.drain_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(provider.drain_entered.wait(), timeout=2)
            provider._revision = 99
            provider.drain_gate.set()
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(task, timeout=2)
            first = c0.exception
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNone(provider.published)
            self.assertEqual(provider.claim, "SN100001")
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_raw_message_absent(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        provider.fail_drain = STAGED
        try:
            try:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            except HandoverQuarantined:
                formatted = traceback.format_exc()
                self.assertNotIn("SN100001", formatted)
                self.assertNotIn("1-1.2", formatted)
                self.assertNotIn("staged failure", formatted.lower())
            else:
                self.fail("expected quarantine")
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_current_none_dirty_cleans(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world(
            routes=("wired",), published=None, held=("LEFTALT",), rev=5)
        provider._routes = (kinds["wired"],)
        try:
            proof = await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            self.assertEqual(proof.lease.route, kinds["wired"])
            self.assertEqual(remapping.held_outputs, set())
            self.assertIn("retire-unpublish", ledger)
            self.assertIn("publish", ledger)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_fence_both_attempted_cleanup_clears(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world(held=("LEFTALT",))
        remapping.fail_fence = STAGED
        provider.fail_fence = STAGED
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertEqual(remapping.fence_calls, 1)
            self.assertEqual(provider.fence_calls, 1)
            self.assertEqual(remapping.cleanup_calls, 1)
            self.assertEqual(remapping.held_outputs, set())
            self.assertIsNotNone(provider.published)
            self.assertEqual(provider.claim, "SN100001")
            self.assertEqual(provider.publish_calls, 0)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_fresh_coordinator_cannot_bypass_quarantine(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds, _ = _world()
        remapping.wrong_ack = True
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            self.assertTrue(provider._quarantined)
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c1.exception)
            fresh = NagaHandoverCandidate(current=None, remapping=FakeRemappingOwner([]),
                                          provider=provider)
            with self.assertRaises(HandoverQuarantined):
                await asyncio.wait_for(fresh.request_handover(kinds["wired"]), timeout=2)
            self.assertEqual(provider.provisional_calls, 0)
            self.assertEqual(provider.publish_calls, 0)
            try:
                await asyncio.wait_for(fresh.join(), timeout=2)
            except (HandoverQuarantined, HandoverStale, HandoverBlocked):
                pass
            try:
                await asyncio.wait_for(fresh.aclose(), timeout=2)
            except (HandoverQuarantined, HandoverStale, HandoverBlocked):
                pass
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_present_and_removed_contradictory_rejected(self):
        loop, records, old = _start_capture()
        from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot
        from openrazer_daemon.misc.naga_handover_identity import HandoverRejected
        ledger, remapping, provider, candidate, kinds, incarnation = _world()
        route = kinds["wired"]
        try:
            with self.assertRaises(HandoverRejected):
                VerifiedSnapshot(incarnation=incarnation, revision=9, routes=(route,),
                                 removals=(route,), published=None, claim=route.serial)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
