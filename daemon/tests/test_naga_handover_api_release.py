# SPDX-License-Identifier: GPL-2.0-or-later
"""Shutdown release proof: positive cleanup, fail-closed unknown/missing."""

import asyncio
import json
import unittest

from daemon.tests.naga_handover_api_fakes import PEER, allow_all, api_world
from daemon.tests.naga_handover_api_fakes import begin_payload, complete_payload, outcome_payload
from openrazer_daemon.misc.naga_handover_api import ApiError


def _loop_records():
    loop = asyncio.get_running_loop()
    recs = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: recs.append(ctx))
    return loop, recs, old


async def _settle(loop, old):
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    try:
        loop.set_exception_handler(old)
    except Exception:
        pass


class ReleasePositiveTest(unittest.IsolatedAsyncioTestCase):
    async def test_invalidated_provisional_cleans_with_proof(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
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
            broker.note_peer_disconnect(PEER)
            provider.provisional_gate.set()
            try:
                await asyncio.wait_for(comp, timeout=5)
            except BaseException:
                pass
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNone(provider.published)
            self.assertIsNotNone(provider._provisional)
            self.assertGreater(provider.held_count(), 0)
            cur_before = broker._candidate.current_lease
            self.assertIsNotNone(cur_before)
            claim_before = provider.claim
            await broker.close()
            self.assertEqual(provider.held_count(), 0)
            self.assertIsNone(provider._provisional)
            self.assertIsNone(broker._candidate.current_lease)
            self.assertEqual(provider.claim, claim_before)
            self.assertTrue(broker._reg.is_quarantined() or broker._candidate.quarantined)
            self.assertEqual(provider.publish_calls, 0)
            self.assertGreaterEqual(provider.release_calls, 1)
            self.assertGreaterEqual(provider.verify_calls, 1)
            self.assertIn("resource-close", ledger)
        finally:
            try:
                await broker.close()
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_empty_clean_fences_and_drains(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all, published=None)
        try:
            self.assertIsNone(provider.published)
            self.assertEqual(provider.held_count(), 0)
            await broker.close()
            self.assertGreaterEqual(provider.fence_calls, 1)
            self.assertGreaterEqual(provider.drain_calls, 1)
            self.assertEqual(provider.held_count(), 0)
        finally:
            try:
                await broker.close()
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_current_none_dirty_provisional_cleans(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all, published=None)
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
            abort = asyncio.create_task(broker.abort(PEER, outcome_payload(begin["ticket"])))
            await asyncio.sleep(0.05)
            provider.provisional_gate.set()
            try:
                await asyncio.wait_for(abort, timeout=5)
            except BaseException:
                pass
            try:
                await asyncio.wait_for(comp, timeout=5)
            except BaseException:
                pass
            self.assertEqual(provider.publish_calls, 0)
            self.assertGreater(provider.held_count(), 0)
            await broker.close()
            self.assertEqual(provider.held_count(), 0)
            self.assertEqual(provider.publish_calls, 0)
        finally:
            try:
                await broker.close()
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_unknown_allocation_never_cleans(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all, published=None)
        try:
            provider.inject_unknown()
            self.assertGreater(provider.held_count(), 0)
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertTrue(broker._reg.is_quarantined())
            self.assertGreater(provider.held_count(), 0)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.release_calls, 1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_orphaned_real_provisional_never_cleans(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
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
            broker.note_peer_disconnect(PEER)
            provider.provisional_gate.set()
            try:
                await asyncio.wait_for(comp, timeout=5)
            except BaseException:
                pass
            self.assertEqual(provider.publish_calls, 0)
            self.assertIsNotNone(provider._provisional)
            held_before = provider.held_count()
            self.assertGreater(held_before, 0)
            cur_before = broker._candidate.current_lease
            provider.clear_provisional_without_close()
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertEqual(provider.held_count(), held_before)
            self.assertIs(broker._candidate.current_lease, cur_before)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.release_calls, 1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_fail_provisional_dispatch_leaves_unknown(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            provider.fail_provisional = True
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            out = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
            self.assertEqual(out["status"], "quarantined")
            self.assertEqual(provider.publish_calls, 0)
            self.assertEqual(provider.held_count(), 1)
            cur_before = broker._candidate.current_lease
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertEqual(provider.held_count(), 1)
            self.assertIs(broker._candidate.current_lease, cur_before)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])


class ReleaseFailClosedTest(unittest.IsolatedAsyncioTestCase):
    async def test_missing_and_forged_proofs_fail_closed(self):
        modes = ["type", "issuer", "incarnation", "nonce", "bool", "stale", "after", "after_close"]
        for mode in modes:
            loop, recs, old = _loop_records()
            ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
            try:
                snap = json.loads(await broker.get_snapshot(PEER))
                wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
                begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
                owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
                self.assertEqual(owned["status"], "owned")
                cur_before = broker._candidate.current_lease
                claim_before = provider.claim
                provider.wrong_release = mode
                with self.assertRaises(ApiError) as ctx:
                    await broker.close()
                self.assertEqual(ctx.exception.suffix, "Unavailable", mode)
                err1 = broker._shutdown.cached_error()
                self.assertIsNotNone(err1)
                self.assertEqual(provider.claim, claim_before)
                self.assertTrue(broker._reg.is_quarantined())
                self.assertIs(broker._candidate.current_lease, cur_before, mode)
                if mode == "after":
                    self.assertGreaterEqual(provider.held_count(), 1, mode)
                else:
                    self.assertEqual(provider.held_count(), 0, mode)
                with self.assertRaises(ApiError) as ctx2:
                    await broker.close()
                self.assertIs(ctx2.exception, err1, mode)
                self.assertEqual(provider.release_calls, 1, mode)
            finally:
                await _settle(loop, old)
            self.assertEqual(recs, [], mode)

    async def test_native_verify_result_must_be_exact_none(self):
        for bad in (False, True, "ok"):
            loop, recs, old = _loop_records()
            ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
            try:
                snap = json.loads(await broker.get_snapshot(PEER))
                wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
                begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
                await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
                provider.verify_release = lambda proof, _b=bad: _b
                with self.assertRaises(ApiError) as ctx:
                    await broker.close()
                self.assertEqual(ctx.exception.suffix, "Unavailable")
                self.assertIsNotNone(broker._shutdown.cached_error())
                self.assertTrue(broker._reg.is_quarantined())
            finally:
                await _settle(loop, old)
            self.assertEqual(recs, [])

    async def test_missing_protocol_and_snapshot_throw(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            provider.release_owned_resources = None
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertTrue(broker._reg.is_quarantined())
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])
        loop2, recs2, old2 = _loop_records()
        _, provider2, broker2, _, _ = api_world(auth=allow_all)
        try:
            provider2.fail_snapshot = True
            with self.assertRaises(ApiError):
                await broker2.close()
            self.assertIsNotNone(broker2._shutdown.cached_error())
            self.assertTrue(broker2._reg.is_quarantined())
        finally:
            await _settle(loop2, old2)
        self.assertEqual(recs2, [])
        loop3, recs3, old3 = _loop_records()
        _, provider3, broker3, _, _ = api_world(auth=allow_all)
        try:
            provider3.current_release_version = None
            with self.assertRaises(ApiError):
                await broker3.close()
            self.assertIsNotNone(broker3._shutdown.cached_error())
        finally:
            await _settle(loop3, old3)
        self.assertEqual(recs3, [])

    async def test_epoch_changed_while_gated_fails(self):
        loop, recs, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            provider.release_gate = asyncio.Event()
            closer = asyncio.create_task(broker.close())
            for _ in range(200):
                await asyncio.sleep(0.01)
                if provider.release_entered.is_set():
                    break
            self.assertTrue(provider.release_entered.is_set())
            provider._revision = snap["revision"] + 1
            provider.release_gate.set()
            with self.assertRaises(ApiError) as ctx:
                await asyncio.wait_for(closer, timeout=5)
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
        finally:
            try:
                provider.release_gate.set()
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_fail_retire_and_fail_close(self):
        loop, recs, old = _loop_records()
        _, provider, broker, _, _ = api_world(auth=allow_all)
        try:
            snap = json.loads(await broker.get_snapshot(PEER))
            wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            old_pub = provider.published
            cur_before = broker._candidate.current_lease
            provider.fail_retire = Exception("staged")
            with self.assertRaises(ApiError) as ctx:
                await broker.close()
            self.assertEqual(ctx.exception.suffix, "Unavailable")
            err1 = broker._shutdown.cached_error()
            self.assertIs(provider.published, old_pub)
            self.assertIs(broker._candidate.current_lease, cur_before)
            self.assertGreaterEqual(provider.release_calls, 1)
            with self.assertRaises(ApiError) as ctx2:
                await broker.close()
            self.assertIs(ctx2.exception, err1)
            self.assertEqual(provider.release_calls, 1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])
        loop2, recs2, old2 = _loop_records()
        _, provider2, broker2, _, _ = api_world(auth=allow_all, published=None)
        try:
            snap2 = json.loads(await broker2.get_snapshot(PEER))
            wired2 = [r["route_id"] for r in snap2["routes"] if r["transport"] == "wired"][0]
            begin2 = json.loads(await broker2.begin(PEER, begin_payload(snap2["incarnation"], snap2["revision"], wired2)))
            comp2 = asyncio.create_task(broker2.complete(PEER, complete_payload(begin2["ticket"], begin2["source_lease_id"])))
            try:
                await asyncio.wait_for(comp2, timeout=5)
            except BaseException:
                pass
            provider2.fail_close_kinds = {"published"}
            with self.assertRaises(ApiError):
                await broker2.close()
            self.assertIsNotNone(broker2._shutdown.cached_error())
            self.assertGreater(provider2.held_count(), 0)
        finally:
            await _settle(loop2, old2)
        self.assertEqual(recs2, [])


if __name__ == "__main__":
    unittest.main()
