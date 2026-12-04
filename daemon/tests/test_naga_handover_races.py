# SPDX-License-Identifier: GPL-2.0-or-later
"""Races: cancellation, invalidation, close, exclusive publication."""

import asyncio
import unittest

from openrazer_daemon.misc.naga_handover_ports import HandoverBusy
from openrazer_daemon.misc.naga_handover_ports import HandoverQuarantined
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_candidate import NagaHandoverCandidate
from daemon.tests.naga_handover_fakes import FakeProviderOwner
from daemon.tests.naga_handover_fakes import FakeRemappingOwner
from daemon.tests.naga_handover_fakes import make_lease
from daemon.tests.naga_handover_fakes import wired_pair

EXPECTED = ["fence", "outputs-release", "grab-stop-ACK", "provider-drain",
            "retire-unpublish", "target-reverify", "single-activate", "publish"]


def _world(*, serial="SN100001", gen=7, rev=2, routes=("hyperspeed", "wired"),
           removals=(), published="hyperspeed", held=("LEFTALT",)):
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
    return ledger, remapping, provider, candidate, by_kind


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


class RaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_cancel_does_not_kill_owned(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.cleanup_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            task.cancel()
            remapping.cleanup_gate.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
            try:
                await asyncio.wait_for(candidate.join(), timeout=2)
            except HandoverStale as first:
                try:
                    await asyncio.wait_for(candidate.join(), timeout=2)
                except HandoverStale as second:
                    self.assertIs(first, second)
                else:
                    self.fail("expected cached stale")
            else:
                self.fail("expected stale")
            self.assertIn("outputs-release", ledger)
            self.assertNotIn("publish", ledger)
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNotNone(candidate.current_lease)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_cancel_before_owned_entry(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world(held=())
        remapping.cleanup_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            for _ in range(200):
                if candidate._op is not None:
                    break
                await asyncio.sleep(0)
            self.assertIsNotNone(candidate._op)
            self.assertFalse(remapping.cleanup_entered.is_set())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
            remapping.cleanup_gate.set()
            try:
                await asyncio.wait_for(candidate.join(), timeout=2)
            except (HandoverStale, HandoverQuarantined) as first:
                try:
                    await asyncio.wait_for(candidate.join(), timeout=2)
                except (HandoverStale, HandoverQuarantined) as second:
                    self.assertIs(first, second)
                else:
                    self.fail("expected cached error")
            else:
                self.fail("expected cached error")
            self.assertEqual(provider.publish_calls, 0)
            self.assertNotIn("publish", ledger)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_invalidate_during_cleanup_suppresses(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.cleanup_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            candidate.invalidate()
            remapping.cleanup_gate.set()
            with self.assertRaises((HandoverStale, HandoverQuarantined)):
                await asyncio.wait_for(task, timeout=2)
            self.assertNotIn("publish", ledger)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_invalidate_during_provisional_suppresses(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        provider.provisional_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(provider.provisional_entered.wait(), timeout=2)
            candidate.invalidate()
            provider.provisional_gate.set()
            with self.assertRaises((HandoverStale, HandoverQuarantined)):
                await asyncio.wait_for(task, timeout=2)
            self.assertIsNone(provider.published)
            self.assertEqual(provider.claim, "SN100001")
            self.assertEqual(provider.publish_calls, 0)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_busy_reentrant(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.cleanup_gate = asyncio.Event()
        first = None
        try:
            first = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            with self.assertRaises(HandoverBusy):
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            remapping.cleanup_gate.set()
            proof = await asyncio.wait_for(first, timeout=2)
            self.assertEqual(proof.lease.route, kinds["wired"])
        finally:
            await _finish(candidate, remapping, provider, [first], loop, old)
        self.assertEqual(records, [])

    async def test_close_idle_releases_held(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world(
            routes=("hyperspeed",), published="hyperspeed", held=("LEFTALT",))
        try:
            self.assertEqual(remapping.held_outputs, {"LEFTALT"})
            await asyncio.wait_for(candidate.aclose(), timeout=2)
            await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertEqual(remapping.held_outputs, set())
            self.assertEqual(remapping.grabs, set())
            self.assertIsNone(candidate.current_lease)
            self.assertIsNone(provider.published)
            self.assertEqual(provider.claim, "SN100001")
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_exclusive_publication(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        try:
            proof = await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            self.assertEqual(ledger, EXPECTED)
            self.assertIs(provider.published, proof.lease)
            self.assertEqual(remapping.held_outputs, set())
            self.assertEqual(remapping.grabs, set())
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_close_after_success_cleans_current(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        try:
            proof = await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            self.assertIsNotNone(provider.published)
            remapping.held_outputs.add("NEW_HELD")
            remapping.grabs.add("iface-02")
            await asyncio.wait_for(candidate.aclose(), timeout=2)
            self.assertIsNone(provider.published)
            self.assertIsNone(candidate.current_lease)
            self.assertEqual(remapping.held_outputs, set())
            self.assertEqual(remapping.grabs, set())
            self.assertEqual(provider.claim, "SN100001")
            await asyncio.wait_for(candidate.join(), timeout=2)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_close_after_failure_raises_cached(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.wrong_ack = True
        try:
            with self.assertRaises(HandoverQuarantined) as c0:
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            first = c0.exception
            calls = remapping.cleanup_calls
            with self.assertRaises(HandoverQuarantined) as c1:
                await asyncio.wait_for(candidate.aclose(), timeout=2)
            self.assertIs(first, c1.exception)
            with self.assertRaises(HandoverQuarantined) as c2:
                await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertIs(first, c2.exception)
            self.assertEqual(remapping.cleanup_calls, calls)
            self.assertEqual(provider.publish_calls, 0)
        finally:
            await _finish(candidate, remapping, provider, [], loop, old)
        self.assertEqual(records, [])

    async def test_cancel_waiter_then_new_request_busy(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.cleanup_gate = asyncio.Event()
        first = None
        try:
            first = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(first, timeout=2)
            with self.assertRaises(HandoverBusy):
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            self.assertEqual(remapping.cleanup_calls, 1)
            remapping.cleanup_gate.set()
            try:
                await asyncio.wait_for(candidate.join(), timeout=2)
            except (HandoverStale, HandoverQuarantined):
                pass
            else:
                self.fail("expected cached error")
            self.assertEqual(provider.publish_calls, 0)
        finally:
            await _finish(candidate, remapping, provider, [first], loop, old)
        self.assertEqual(records, [])

    async def test_two_cancels_no_late_publish(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        remapping.cleanup_gate = asyncio.Event()
        first = None
        joiner = None
        try:
            first = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(first, timeout=2)
            joiner = asyncio.create_task(candidate.join())
            await asyncio.sleep(0)
            joiner.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(joiner, timeout=2)
            remapping.cleanup_gate.set()
            try:
                await asyncio.wait_for(candidate.join(), timeout=2)
            except (HandoverStale, HandoverQuarantined) as first_err:
                try:
                    await asyncio.wait_for(candidate.join(), timeout=2)
                except (HandoverStale, HandoverQuarantined) as second_err:
                    self.assertIs(first_err, second_err)
                else:
                    self.fail("expected cached error")
            else:
                self.fail("expected cached error")
            self.assertEqual(provider.publish_calls, 0)
            self.assertEqual(remapping.cleanup_calls, 1)
        finally:
            await _finish(candidate, remapping, provider, [first, joiner], loop, old)
        self.assertEqual(records, [])

    async def test_invalidate_while_provisional_blocks_new(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world()
        provider.provisional_gate = asyncio.Event()
        task = None
        try:
            task = asyncio.create_task(candidate.request_handover(kinds["wired"]))
            await asyncio.wait_for(provider.provisional_entered.wait(), timeout=2)
            candidate.invalidate()
            with self.assertRaises((HandoverBusy, HandoverStale, HandoverQuarantined)):
                await asyncio.wait_for(candidate.request_handover(kinds["wired"]), timeout=2)
            provider.provisional_gate.set()
            with self.assertRaises((HandoverStale, HandoverQuarantined)):
                await asyncio.wait_for(task, timeout=2)
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNone(provider.published)
        finally:
            await _finish(candidate, remapping, provider, [task], loop, old)
        self.assertEqual(records, [])

    async def test_close_join_cancel_does_not_abandon(self):
        loop, records, old = _start_capture()
        ledger, remapping, provider, candidate, kinds = _world(
            routes=("hyperspeed",), published="hyperspeed", held=("LEFTALT",))
        remapping.cleanup_gate = asyncio.Event()
        closer = None
        try:
            closer = asyncio.create_task(candidate.aclose())
            await asyncio.wait_for(remapping.cleanup_entered.wait(), timeout=2)
            closer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(closer, timeout=2)
            remapping.cleanup_gate.set()
            await asyncio.wait_for(candidate.join(), timeout=2)
            self.assertEqual(remapping.held_outputs, set())
            self.assertIsNone(provider.published)
        finally:
            await _finish(candidate, remapping, provider, [closer], loop, old)
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
