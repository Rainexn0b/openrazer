# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import json
import unittest
from daemon.tests.naga_handover_api_fakes import PEER, OTHER, allow_all, api_world, begin_payload, complete_payload, outcome_payload
from openrazer_daemon.misc.naga_handover_api import ApiError, CONSUMER_NAME, dumps_strict


def _loop_records():
    loop = asyncio.get_running_loop()
    records = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: records.append(ctx))
    return loop, records, old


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


class LifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_cached_complete_cap_binding(self):
        owner = [PEER]
        ledger, provider, broker, kinds, inc = api_world(auth=lambda s: s == owner[0])
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        ticket = begin["ticket"]
        source = begin["source_lease_id"]
        comp = json.loads(await broker.complete(PEER, complete_payload(ticket, source)))
        self.assertEqual(comp["status"], "owned")
        owner[0] = OTHER
        broker.note_name_owner_changed(CONSUMER_NAME, PEER, OTHER)
        await asyncio.sleep(0)
        with self.assertRaises(ApiError) as ctx:
            await broker.complete(OTHER, complete_payload(ticket, source))
        self.assertEqual(ctx.exception.suffix, "Stale")
        with self.assertRaises(ApiError):
            await broker.get_outcome(OTHER, outcome_payload(ticket))
        await broker.close()

    async def test_same_unique_reacquire_invalidates(self):
        owner = [PEER]
        ledger, provider, broker, kinds, inc = api_world(auth=lambda s: s == owner[0])
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        broker.note_name_owner_changed(CONSUMER_NAME, PEER, "")
        broker.note_name_owner_changed(CONSUMER_NAME, "", PEER)
        await asyncio.sleep(0)
        with self.assertRaises(ApiError) as ctx:
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertEqual(ctx.exception.suffix, "Stale")
        await broker.close()

    async def test_cached_wrong_source_rejected(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        self.assertEqual(owned["status"], "owned")
        wrong = "f" * 32 if begin["source_lease_id"] != "f" * 32 else "e" * 32
        with self.assertRaises(ApiError) as ctx:
            await broker.complete(PEER, complete_payload(begin["ticket"], wrong))
        self.assertEqual(ctx.exception.suffix, "Stale")
        self.assertEqual(provider.publish_calls, 1)
        await broker.close()

    async def test_begin_cancel_no_leak(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        payload = begin_payload(snap["incarnation"], snap["revision"], wired)
        task = asyncio.create_task(broker.begin(PEER, payload))
        await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except BaseException:
            pass
        await asyncio.sleep(0.1)
        self.assertIsNone(broker._pending)
        await broker.close()
        await _settle([], loop, old)
        self.assertEqual(records, [])

    async def test_two_cancel_waiters_no_log(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))

        async def _waiter():
            return await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))
        first = asyncio.create_task(_waiter())
        second = asyncio.create_task(_waiter())
        await asyncio.sleep(0)
        first.cancel()
        second.cancel()
        for t in (first, second):
            try:
                await t
            except BaseException:
                pass
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(out["status"], "awaiting_cleanup")
        await broker.abort(PEER, outcome_payload(begin["ticket"]))
        await broker.close()
        await _settle([], loop, old)
        self.assertEqual(records, [])

    async def test_epoch_pinned_and_revoked(self):
        from daemon.tests.naga_handover_fakes import make_route
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        old_hex = snap["incarnation"]
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(old_hex, snap["revision"], wired)))
        self.assertEqual(begin["incarnation"], old_hex)
        old_pub = provider.published
        if old_pub is not None:
            provider.retire_unpublish(old_pub)
        new_inc = object()
        new_recv = make_route("hyperspeed", "SN100001", 8, new_inc, "/sys/devices/pci0000:00/usb1/1-2/1-2.1")
        provider._incarnation = new_inc
        provider._routes = (new_recv,)
        provider._removals = ()
        provider._published = None
        provider._revision = snap["revision"] + 1
        fresh = json.loads(await broker.get_snapshot(PEER))
        self.assertNotEqual(fresh["incarnation"], old_hex)
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(out["incarnation"], old_hex)
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_shutdown_before_ack(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        await broker.close()
        await broker.close()
        self.assertIsNone(broker._pending)
        self.assertEqual(provider.publish_calls, 0)
        await _settle([], loop, old)
        self.assertEqual(records, [])

    async def test_shutdown_during_activation(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.provisional_gate = asyncio.Event()
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        comp_task = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if provider.provisional_entered.is_set():
                break
        self.assertTrue(provider.provisional_entered.is_set())
        close_task = asyncio.create_task(broker.close())
        await asyncio.sleep(0.05)
        provider.provisional_gate.set()
        await asyncio.wait_for(close_task, timeout=5)
        try:
            await asyncio.wait_for(comp_task, timeout=5)
        except BaseException:
            pass
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()
        await _settle([comp_task], loop, old)
        self.assertEqual(records, [])

    async def test_shutdown_after_owned(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        self.assertEqual(owned["status"], "owned")
        first_publish = provider.publish_calls
        await broker.close()
        await broker.close()
        self.assertEqual(provider.publish_calls, first_publish)
        self.assertIsNone(provider.published)
        await _settle([], loop, old)
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()


class CapBindingTest(unittest.IsolatedAsyncioTestCase):
    async def test_A_owned_matches_snapshot(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        src_before = snap["published"]["lease_id"] if snap["published"] else None
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        self.assertEqual(owned["status"], "owned")
        fresh = json.loads(await broker.get_snapshot(PEER))
        self.assertIsNotNone(fresh["published"])
        self.assertEqual(owned["lease_id"], fresh["published"]["lease_id"])
        self.assertEqual(owned["source_lease_id"], begin["source_lease_id"])
        self.assertEqual(src_before, begin["source_lease_id"])
        pub_route = fresh["published"]["route_id"]
        again = json.loads(await broker.get_snapshot(PEER))
        self.assertEqual(again["published"]["route_id"], pub_route)
        self.assertEqual(again["published"]["lease_id"], fresh["published"]["lease_id"])
        await broker.close()

    async def test_A_unresolved_published_stable(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        first_pub = owned["lease_id"]
        first_route = owned["target_route_id"]
        provider._routes = (kinds["hyperspeed"],)
        provider._removals = ()
        s1 = json.loads(await broker.get_snapshot(PEER))
        self.assertIsNotNone(s1["published"])
        s2 = json.loads(await broker.get_snapshot(PEER))
        self.assertEqual(s1["published"]["lease_id"], s2["published"]["lease_id"])
        self.assertEqual(s1["published"]["route_id"], s2["published"]["route_id"])
        self.assertEqual(s1["published"]["lease_id"], first_pub)
        self.assertEqual(s1["published"]["route_id"], first_route)
        await broker.close()

    async def test_B_null_vs_sentinel(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all, published=None)
        snap = json.loads(await broker.get_snapshot(PEER))
        self.assertIsNone(snap["published"])
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        self.assertIsNone(begin["source_lease_id"])
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], None)))
        self.assertEqual(owned["status"], "owned")
        self.assertIsNone(owned["source_lease_id"])
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(out, owned)
        abort_out = json.loads(await broker.abort(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(abort_out, owned)
        await broker.close()
        ledger2, provider2, broker2, kinds2, inc2 = api_world(auth=allow_all)
        snap2 = json.loads(await broker2.get_snapshot(PEER))
        wired2 = [r["route_id"] for r in snap2["routes"] if r["transport"] == "wired"][0]
        begin2 = json.loads(await broker2.begin(PEER, begin_payload(snap2["incarnation"], snap2["revision"], wired2)))
        owned2 = json.loads(await broker2.complete(PEER, complete_payload(begin2["ticket"], begin2["source_lease_id"])))
        self.assertIsNotNone(owned2["source_lease_id"])
        with self.assertRaises(ApiError) as ctx:
            await broker2.complete(PEER, complete_payload(begin2["ticket"], None))
        self.assertEqual(ctx.exception.suffix, "Stale")
        await broker2.close()

    async def test_B_epoch_old_stale(self):
        from daemon.tests.naga_handover_fakes import make_route
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        old_hex = owned["incarnation"]
        old_pub = provider.published
        if old_pub is not None:
            provider.retire_unpublish(old_pub)
        new_inc = object()
        new_recv = make_route("hyperspeed", "SN100001", 8, new_inc, "/sys/devices/pci0000:00/usb1/1-2/1-2.1")
        provider._incarnation = new_inc
        provider._routes = (new_recv,)
        provider._removals = ()
        provider._published = None
        provider._revision = snap["revision"] + 1
        fresh = json.loads(await broker.get_snapshot(PEER))
        self.assertNotEqual(fresh["incarnation"], old_hex)
        with self.assertRaises(ApiError) as ctx:
            await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))
        self.assertEqual(ctx.exception.suffix, "Stale")
        with self.assertRaises(ApiError):
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        await broker.close()

    async def test_C_unrelated_ignored_coalesced(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        broker.note_peer_disconnect(":1.999")
        await asyncio.sleep(0.05)
        self.assertTrue(broker._reg.is_peer_valid())
        self.assertIsNotNone(broker._pending)
        for _ in range(5):
            broker.note_name_owner_changed(CONSUMER_NAME, PEER, OTHER)
        await asyncio.sleep(0.1)
        self.assertTrue(broker._reg.is_quarantined())
        self.assertIsNotNone(broker._revoke_task)
        first_task = broker._revoke_task
        for _ in range(3):
            broker.note_name_owner_changed(CONSUMER_NAME, OTHER, ":1.102")
        await asyncio.sleep(0.05)
        self.assertIs(first_task, broker._revoke_task)
        with self.assertRaises(ApiError):
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_D_fail_retire_keeps_claim(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        old_published = provider.published
        self.assertIsNotNone(old_published)
        provider.fail_retire = Exception("staged")
        with self.assertRaises(ApiError) as ctx:
            await broker.aclose()
        self.assertEqual(ctx.exception.suffix, "Unavailable")
        err1 = broker._shutdown.cached_error()
        self.assertIsNotNone(err1)
        self.assertIs(provider.published, old_published)
        self.assertIsNotNone(broker._candidate.current_lease)
        with self.assertRaises(ApiError) as ctx2:
            await broker.aclose()
        self.assertIs(broker._shutdown.cached_error(), err1)
        provider.fail_retire = None
        with self.assertRaises(ApiError):
            await broker.aclose()
        self.assertIs(broker._shutdown.cached_error(), err1)

    async def test_G_cancel_all_complete_terminal(self):
        loop, records, old = _loop_records()
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.provisional_gate = asyncio.Event()
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        t1 = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        t2 = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if provider.provisional_entered.is_set():
                break
        self.assertTrue(provider.provisional_entered.is_set())
        t1.cancel()
        t2.cancel()
        for t in (t1, t2):
            try:
                await t
            except BaseException:
                pass
        provider.provisional_gate.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if broker._pending is None:
                break
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertIn(out["status"], ("owned", "quarantined"))
        self.assertNotEqual(out["status"], "in_progress")
        await broker.close()
        await _settle([], loop, old)
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
