# SPDX-License-Identifier: GPL-2.0-or-later
"""Shutdown release validation regressions: unblock, exact set, fence."""

import asyncio
import json
import unittest
from dataclasses import replace

from daemon.tests.naga_handover_api_fakes import PEER, allow_all, api_world
from daemon.tests.naga_handover_api_fakes import begin_payload, complete_payload
from openrazer_daemon.misc.naga_handover_api import ApiError


def _loop_records():
    loop = asyncio.get_running_loop()
    recs = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: recs.append(ctx))
    return loop, recs, old


async def _settle(tasks, loop, old):
    for t in tasks:
        if t is None:
            continue
        if not t.done():
            t.cancel()
        try:
            await asyncio.wait_for(t, timeout=2)
        except BaseException:
            pass
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    try:
        loop.set_exception_handler(old)
    except Exception:
        pass


async def _gated_loss_provisional(provider, broker):
    """Begin, gate the effect, lose the peer, release: provisional held."""
    snap = json.loads(await broker.get_snapshot(PEER))
    wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
    provider.provisional_gate = asyncio.Event()
    begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
    comp = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if provider.provisional_entered.is_set():
            break
    assert provider.provisional_entered.is_set()
    broker.note_peer_disconnect(PEER)
    provider.provisional_gate.set()
    try:
        await asyncio.wait_for(comp, timeout=5)
    except BaseException:
        pass
    assert provider.publish_calls == 0
    assert provider.published is None
    assert provider._provisional is not None
    assert provider.held_count() > 0
    return broker._candidate.current_lease


class PinFailureUnblocksTest(unittest.IsolatedAsyncioTestCase):
    async def test_begin_fail_snapshot_close_unblocks_and_joins(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            self.assertIsNotNone(broker._pending)
            provider.fail_snapshot = True
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertTrue(broker._remote._ack_event.is_set())
            self.assertIsNone(broker._pending)
            core = broker._candidate._op
            if core is not None and core.task is not None:
                self.assertTrue(core.task.done())
            self.assertEqual(provider.publish_calls, 0)
            self.assertTrue(broker._reg.is_quarantined())
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.publish_calls, 0)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])


class ExactClosedSetTest(unittest.IsolatedAsyncioTestCase):
    async def test_omit_or_pad_closed_ids_stale(self):
        modes = ["omit_all", "pad_prior"]
        for mode in modes:
            loop, recs, old = _loop_records()
            ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
            try:
                cur_before = await _gated_loss_provisional(provider, broker)
                prior = [rec["id"] for rec in provider._resources.values() if rec["closed"]]
                self.assertTrue(prior)
                orig = provider.release_owned_resources

                async def evil(nonce, _orig=orig, _mode=mode, _prior=prior):
                    proof = await _orig(nonce)
                    if _mode == "omit_all":
                        return replace(proof, closed=())
                    return replace(proof, closed=tuple(proof.closed) + tuple(_prior[:1]))

                provider.release_owned_resources = evil
                with self.assertRaises(ApiError) as ctx:
                    await broker.close()
                self.assertEqual(ctx.exception.suffix, "Unavailable", mode)
                err1 = broker._shutdown.cached_error()
                self.assertIsNotNone(err1)
                self.assertEqual(provider.held_count(), 0, mode)
                self.assertIs(broker._candidate.current_lease, cur_before, mode)
                with self.assertRaises(ApiError) as ctx2:
                    await broker.close()
                self.assertIs(ctx2.exception, err1, mode)
            finally:
                await _settle([], loop, old)
            self.assertEqual(recs, [], mode)


class VersionFenceTest(unittest.IsolatedAsyncioTestCase):
    async def test_exhausted_version_fails_closed_no_reuse(self):
        loop, recs, old = _loop_records()
        top = (1 << 64) - 1
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            old_pub = provider.published
            cur_before = broker._candidate.current_lease
            provider._resource_version = top
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertEqual(provider.current_release_version(), top)
            self.assertGreaterEqual(provider.held_count(), 1)
            self.assertIs(provider.published, old_pub)
            self.assertIs(broker._candidate.current_lease, cur_before)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.current_release_version(), top)
            self.assertEqual(provider.release_calls, 1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])


class FinalBookkeepingTest(unittest.IsolatedAsyncioTestCase):
    async def test_contradictory_published_blocks_despite_none_verify(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            cur_before = broker._candidate.current_lease
            broker._candidate._current = None
            provider.verify_release = lambda proof: None
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertIsNotNone(provider.published)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertIsNone(broker._candidate.current_lease)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_claim_swap_during_gate_blocks_at_final(self):
        from daemon.tests.naga_handover_fakes import make_route
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            cur_before = broker._candidate.current_lease
            pin_claim = provider.claim
            provider.release_gate = asyncio.Event()
            closer = asyncio.create_task(broker.close())
            for _ in range(200):
                await asyncio.sleep(0.01)
                if provider.release_entered.is_set():
                    break
            self.assertTrue(provider.release_entered.is_set())
            new_recv = make_route("hyperspeed", "SN100002", 8, inc,
                                  "/sys/devices/pci0000:00/usb1/1-2/1-2.1")
            provider._routes = (new_recv,)
            provider._claim = "SN100002"
            self.assertNotEqual(provider.claim, pin_claim)
            provider.release_gate.set()
            with self.assertRaises(ApiError) as ctx:
                await asyncio.wait_for(closer, timeout=5)
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertEqual(provider.verify_calls, 1)
            self.assertIs(broker._candidate.current_lease, cur_before)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            try:
                provider.release_gate.set()
            except Exception:
                pass
            await _settle([closer], loop, old)
        self.assertEqual(recs, [])


if __name__ == "__main__":
    unittest.main()
