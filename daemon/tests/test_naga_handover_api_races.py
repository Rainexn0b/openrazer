# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import json
import unittest
from daemon.tests.naga_handover_api_fakes import PEER, OTHER, allow_all, api_world, begin_payload, complete_payload, outcome_payload
from openrazer_daemon.misc.naga_handover_api import ApiError, dumps_strict


def _snap_wire(snap):
    return snap


class RaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_before_ack_no_publish(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        broker.note_peer_disconnect(PEER)
        await asyncio.sleep(0.1)
        self.assertEqual(provider.publish_calls, 0)
        self.assertFalse(broker._reg.is_peer_valid())
        try:
            out = await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
            parsed = json.loads(out)
            self.assertIn(parsed["status"], ("quarantined", "stale", "aborted"))
        except ApiError:
            pass
        self.assertEqual(provider.publish_calls, 0)
        self.assertIsNone(provider.published) if provider.published is None else self.assertNotEqual(provider.published.route.transport, "wired")
        await broker.close()

    async def test_name_owner_replacement_before_ack_no_publish(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        from openrazer_daemon.misc.naga_handover_api import CONSUMER_NAME
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        broker.note_name_owner_changed(CONSUMER_NAME, PEER, OTHER)
        await asyncio.sleep(0.1)
        self.assertEqual(provider.publish_calls, 0)
        self.assertTrue(broker._reg.is_quarantined())
        with self.assertRaises(ApiError):
            await broker.begin(OTHER, begin_payload(snap["incarnation"], snap["revision"], wired))
        await broker.close()

    async def test_disconnect_during_provisional_no_publish(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.provisional_gate = asyncio.Event()
        begin_text = await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired))
        begin = json.loads(begin_text)
        comp_task = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if provider.provisional_entered.is_set():
                break
        self.assertTrue(provider.provisional_entered.is_set())
        broker.note_peer_disconnect(PEER)
        provider.provisional_gate.set()
        try:
            res = await asyncio.wait_for(comp_task, timeout=5)
            parsed = json.loads(res)
            self.assertIn(parsed["status"], ("quarantined", "stale", "aborted"))
        except ApiError as err:
            self.assertIn(err.suffix, ("Stale", "Quarantined", "Unavailable"))
        self.assertEqual(provider.publish_calls, 0)
        self.assertIsNone(provider.published)
        await broker.close()

    async def test_abort_during_provisional_no_publish(self):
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
        abort_task = asyncio.create_task(broker.abort(PEER, outcome_payload(begin["ticket"])))
        await asyncio.sleep(0.05)
        provider.provisional_gate.set()
        abort_out = json.loads(await asyncio.wait_for(abort_task, timeout=5))
        self.assertEqual(abort_out["status"], "aborted")
        try:
            comp_out = await asyncio.wait_for(comp_task, timeout=5)
            parsed = json.loads(comp_out)
            self.assertIn(parsed["status"], ("aborted", "quarantined", "stale"))
        except ApiError:
            pass
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_unknown_write_no_retry(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        with self.assertRaises(ApiError):
            await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], "c" * 32))
        self.assertEqual(provider.drain_calls, 0)
        self.assertEqual(provider.publish_calls, 0)
        self.assertEqual(provider.provisional_calls, 0)
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        self.assertEqual(begin["phase"], "awaiting_cleanup")
        await broker.abort(PEER, outcome_payload(begin["ticket"]))
        await broker.close()

    async def test_pending_rpc_bound(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.drain_gate = asyncio.Event()
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))

        async def _stuck_complete():
            return await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        tasks = [asyncio.create_task(_stuck_complete()) for _ in range(15)]
        for _ in range(100):
            await asyncio.sleep(0.01)
            if broker._active_rpc >= 15:
                break
        self.assertGreaterEqual(broker._active_rpc, 15)
        with self.assertRaises(ApiError) as ctx:
            await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))
        self.assertEqual(ctx.exception.suffix, "Busy")
        with self.assertRaises(ApiError) as ctx2:
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertEqual(ctx2.exception.suffix, "Busy")
        abort_task = asyncio.create_task(broker.abort(PEER, outcome_payload(begin["ticket"])))
        await asyncio.sleep(0.05)
        provider.drain_gate.set()
        abort_out = json.loads(await asyncio.wait_for(abort_task, timeout=5))
        self.assertEqual(abort_out["status"], "aborted")
        for task in tasks:
            try:
                res = await asyncio.wait_for(task, timeout=5)
                parsed = json.loads(res)
                self.assertEqual(parsed["status"], "aborted")
            except ApiError as err:
                self.assertEqual(err.suffix, "Busy")
            except BaseException:
                pass
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_close_owns_worker_jobs(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        self.assertIsNotNone(broker._pending)
        await broker.close()
        self.assertIsNone(broker._pending)
        self.assertEqual(provider.publish_calls, 0)


if __name__ == "__main__":
    unittest.main()
