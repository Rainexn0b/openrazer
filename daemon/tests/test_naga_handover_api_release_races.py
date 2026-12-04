# SPDX-License-Identifier: GPL-2.0-or-later
"""Shutdown release races: repeats, waiter cancels, gated activation."""

import asyncio
import json
import unittest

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


class ReleaseRaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_clean_repeat_no_retry(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
            self.assertEqual(owned["status"], "owned")
            first_publish = provider.publish_calls
            await broker.close()
            self.assertEqual(provider.publish_calls, first_publish)
            self.assertIsNone(provider.published)
            self.assertEqual(provider.held_count(), 0)
            rel1 = provider.release_calls
            await broker.close()
            self.assertEqual(provider.release_calls, rel1)
            self.assertEqual(provider.publish_calls, first_publish)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_failed_repeat_same_error_no_retry(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            provider.fail_retire = Exception("staged")
            with self.assertRaises(ApiError):
                await broker.close()
            err1 = broker._shutdown.cached_error()
            rel1 = provider.release_calls
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.release_calls, rel1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_two_waiter_cancels_still_join(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            t1 = asyncio.create_task(broker.close())
            t2 = asyncio.create_task(broker.close())
            await asyncio.sleep(0.02)
            t1.cancel()
            t2.cancel()
            for t in (t1, t2):
                try:
                    await t
                except BaseException:
                    pass
            await broker.close()
            self.assertEqual(provider.held_count(), 0)
            self.assertIsNone(provider.published)
            self.assertEqual(provider.release_calls, 1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_close_while_activate_blocked_waits_for_proof(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        closer = comp = None
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            provider.provisional_gate = asyncio.Event()
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            comp = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
            for _ in range(200):
                await asyncio.sleep(0.01)
                if provider.provisional_entered.is_set():
                    break
            self.assertTrue(provider.provisional_entered.is_set())
            closer = asyncio.create_task(broker.close())
            await asyncio.sleep(0.05)
            self.assertFalse(closer.done())
            provider.provisional_gate.set()
            await asyncio.wait_for(closer, timeout=5)
            try:
                await asyncio.wait_for(comp, timeout=5)
            except BaseException:
                pass
            self.assertEqual(provider.publish_calls, 0)
            self.assertEqual(provider.held_count(), 0)
        finally:
            try:
                if provider.provisional_gate is not None:
                    provider.provisional_gate.set()
            except Exception:
                pass
            await _settle([comp, closer], loop, old)
        self.assertEqual(recs, [])

    async def test_close_after_owned_proof_matches_state(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
            self.assertEqual(owned["status"], "owned")
            n_closed_before = sum(1 for r in provider._resources.values() if r["closed"])
            await broker.close()
            n_closed_after = sum(1 for r in provider._resources.values() if r["closed"])
            self.assertGreater(n_closed_after, n_closed_before)
            self.assertEqual(provider.held_count(), 0)
            self.assertEqual(provider.release_calls, 1)
            self.assertEqual(provider.verify_calls, 1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_epoch_change_during_drain_blocks_foreign_cleanup(self):
        from daemon.tests.naga_handover_fakes import make_lease, make_route
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        closer = None
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            cur_before = broker._candidate.current_lease
            old_held = provider.held_count()
            self.assertGreater(old_held, 0)
            provider.drain_gate = asyncio.Event()
            closer = asyncio.create_task(broker.close())
            for _ in range(200):
                await asyncio.sleep(0.01)
                if provider.drain_entered.is_set():
                    break
            self.assertTrue(provider.drain_entered.is_set())
            new_inc = object()
            new_recv = make_route("hyperspeed", "SN100001", 8, new_inc,
                                  "/sys/devices/pci0000:00/usb1/1-2/1-2.1")
            provider._incarnation = new_inc
            provider._routes = (new_recv,)
            provider._removals = ()
            provider._revision = snap["revision"] + 1
            new_lease = make_lease(new_recv)
            provider._published = new_lease
            provider._track_resource("published", lease=new_lease)
            provider.drain_gate.set()
            with self.assertRaises(ApiError) as ctx:
                await asyncio.wait_for(closer, timeout=5)
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertIs(provider.published, new_lease)
            self.assertEqual(provider.release_calls, 0)
            self.assertIs(broker._candidate.current_lease, cur_before)
            self.assertGreaterEqual(provider.held_count(), 2)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.release_calls, 0)
        finally:
            try:
                provider.drain_gate.set()
            except Exception:
                pass
            await _settle([closer], loop, old)
        self.assertEqual(recs, [])

    async def test_async_verify_wrapper_never_awaited_fails(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            orig = provider.verify_release
            rev_before = provider._revision

            async def evil(proof):
                orig(proof)
                await asyncio.sleep(0)
                provider._revision += 1
                return None

            provider.verify_release = evil
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertEqual(provider._revision, rev_before)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_sync_mutating_verify_stales_post_check(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            orig = provider.verify_release

            def evil2(proof):
                out = orig(proof)
                provider._resource_version += 1
                return out

            provider.verify_release = evil2
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])

    async def test_closed_set_rejects_dup_and_foreign(self):
        from openrazer_daemon.misc.naga_handover_ports import HandoverStale
        from openrazer_daemon.misc.naga_handover_release import ResourceReleaseProof
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            old_pub = provider.published
            provider.retire_unpublish(old_pub)
            self.assertEqual(provider.held_count(), 0)
            nonce0 = object()
            proof0 = await provider.release_owned_resources(nonce0)
            self.assertEqual(proof0.closed, ())
            provider.verify_release(proof0)
            ver = provider.current_release_version()
            rid = next(rec["id"] for rec in provider._resources.values() if rec["closed"])
            dup = ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                       nonce=nonce0, generation=ver, closed=(rid, rid), remaining=0)
            with self.assertRaises(HandoverStale):
                provider.verify_release(dup)
            foreign = ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                           nonce=nonce0, generation=ver, closed=(object(),), remaining=0)
            with self.assertRaises(HandoverStale):
                provider.verify_release(foreign)
        finally:
            await _settle([], loop, old)
        self.assertEqual(recs, [])


if __name__ == "__main__":
    unittest.main()
