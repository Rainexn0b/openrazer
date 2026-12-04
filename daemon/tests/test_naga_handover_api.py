# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import json
import unittest
from daemon.tests.naga_handover_api_fakes import PEER, OTHER, allow_all, api_world, begin_payload, complete_payload, outcome_payload
from openrazer_daemon.misc.naga_handover_api import ApiError, CONSUMER_NAME, INTERFACE, OBJECT_PATH, SERVER_NAME, check_begin_reply, check_outcome_reply, check_snapshot, dumps_strict, loads_strict


class CodecTest(unittest.TestCase):
    def test_closed_keys_and_types(self):
        with self.assertRaises(ApiError):
            loads_strict('{"a":1,"a":2}')
        with self.assertRaises(ApiError):
            loads_strict('{"schema_version":NaN}')
        with self.assertRaises(ApiError):
            loads_strict('{"schema_version":Infinity}')
        with self.assertRaises(ApiError):
            loads_strict('x' * 70000)
        from openrazer_daemon.misc.naga_handover_api import decode_begin_request
        with self.assertRaises(ApiError):
            decode_begin_request('{"schema_version":true,"incarnation":"' + 'a' * 32 + '","revision":2,"target_route_id":"' + 'b' * 32 + '"}')

    def test_64kib_cap(self):
        with self.assertRaises(ApiError):
            loads_strict('"' + 'x' * 70000 + '"')

    def test_bool_int_distinction(self):
        from openrazer_daemon.misc.naga_handover_api import decode_begin_request
        with self.assertRaises(ApiError):
            decode_begin_request('{"schema_version":1,"incarnation":"' + 'a' * 32 + '","revision":true,"target_route_id":"' + 'b' * 32 + '"}')


class BrokerTest(unittest.IsolatedAsyncioTestCase):
    async def test_unauthorized_before_fence(self):
        ledger, provider, broker, kinds, inc = api_world()
        with self.assertRaises(ApiError) as ctx:
            await broker.get_snapshot(OTHER)
        self.assertEqual(ctx.exception.suffix, "Unauthorized")
        self.assertEqual(provider.fence_calls, 0)
        self.assertEqual(provider.drain_calls, 0)
        await broker.close()

    async def test_begin_awaits_cleanup_not_activate(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        check_snapshot(snap)
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        check_begin_reply(begin)
        self.assertEqual(begin["phase"], "awaiting_cleanup")
        self.assertGreater(broker._remote.fence_calls, 0)
        self.assertEqual(provider.drain_calls, 0)
        self.assertEqual(provider.publish_calls, 0)
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(out["status"], "awaiting_cleanup")
        self.assertFalse(out["remapping_ready"])
        await broker.abort(PEER, outcome_payload(begin["ticket"]))
        await broker.close()

    async def test_noop_rejected(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all, routes=("hyperspeed",), published="hyperspeed")
        snap = json.loads(await broker.get_snapshot(PEER))
        target = snap["routes"][0]["route_id"]
        with self.assertRaises(ApiError) as ctx:
            await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], target))
        self.assertEqual(ctx.exception.text, "No handover required.")
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_busy_and_stale(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        with self.assertRaises(ApiError) as ctx:
            await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired))
        self.assertEqual(ctx.exception.suffix, "Busy")
        with self.assertRaises(ApiError) as ctx2:
            await broker.begin(PEER, begin_payload("0" * 32, snap["revision"], wired))
        self.assertEqual(ctx2.exception.suffix, "Stale")
        await broker.abort(PEER, outcome_payload(begin["ticket"]))
        await broker.close()

    async def test_wrong_peer_blocked(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        with self.assertRaises(ApiError):
            await broker.complete(OTHER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertEqual(provider.publish_calls, 0)
        await broker.abort(PEER, outcome_payload(begin["ticket"]))
        await broker.close()

    async def test_false_wrong_ack_blocked(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        false_req = dumps_strict({"schema_version": 1, "ticket": begin["ticket"], "source_lease_id": begin["source_lease_id"], "cleanup_complete": False})
        with self.assertRaises(ApiError):
            await broker.complete(PEER, false_req)
        wrong = "f" * 32 if begin["source_lease_id"] != "f" * 32 else "e" * 32
        with self.assertRaises(ApiError) as ctx:
            await broker.complete(PEER, complete_payload(begin["ticket"], wrong))
        self.assertEqual(ctx.exception.suffix, "Stale")
        self.assertEqual(provider.publish_calls, 0)
        out = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(out["status"], "awaiting_cleanup")
        self.assertEqual(out["error_code"], None)
        comp = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        self.assertEqual(comp["status"], "owned")
        await broker.close()

    async def test_complete_idempotence_no_new_hardware(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        comp = await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        first = json.loads(comp)
        check_outcome_reply(first)
        self.assertEqual(first["status"], "owned")
        self.assertFalse(first["remapping_ready"])
        drain_calls = provider.drain_calls
        publish_calls = provider.publish_calls
        comp2 = await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertEqual(comp2, comp)
        self.assertEqual(provider.drain_calls, drain_calls)
        self.assertEqual(provider.publish_calls, publish_calls)
        out = await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))
        self.assertEqual(out, comp)
        abort_out = await broker.abort(PEER, outcome_payload(begin["ticket"]))
        self.assertEqual(abort_out, comp)
        self.assertEqual(provider.drain_calls, drain_calls)
        await broker.close()

    async def test_abort_before_ack(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        abort_out = json.loads(await broker.abort(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(abort_out["status"], "aborted")
        self.assertEqual(abort_out["error_code"], "aborted")
        self.assertFalse(abort_out["remapping_ready"])
        self.assertEqual(provider.publish_calls, 0)
        self.assertEqual(provider.drain_calls, 0)
        await broker.close()

    async def test_unknown_blocked_no_append(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        with self.assertRaises(ApiError):
            await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], "a" * 32))
        self.assertEqual(broker._remote.fence_calls, 0)
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_bounded_eviction(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired_obj = kinds["wired"]
        recv_obj = kinds["hyperspeed"]
        tickets = []
        for idx in range(17):
            cur_snap = json.loads(await broker.get_snapshot(PEER))
            pub = cur_snap["published"]
            published_route = None
            if pub is not None:
                for r in cur_snap["routes"] + cur_snap["removed_routes"]:
                    if r["route_id"] == pub["route_id"]:
                        published_route = r["transport"]
                        break
            if published_route is None or published_route == "hyperspeed":
                provider._routes = (recv_obj, wired_obj)
                provider._removals = ()
                fresh = json.loads(await broker.get_snapshot(PEER))
                target = [r["route_id"] for r in fresh["routes"] if r["transport"] == "wired"][0]
                begin = json.loads(await broker.begin(PEER, begin_payload(fresh["incarnation"], fresh["revision"], target)))
            else:
                provider._routes = (recv_obj,)
                provider._removals = (wired_obj,)
                fresh = json.loads(await broker.get_snapshot(PEER))
                target = [r["route_id"] for r in fresh["routes"] if r["transport"] == "hyperspeed"][0]
                begin = json.loads(await broker.begin(PEER, begin_payload(fresh["incarnation"], fresh["revision"], target)))
            tickets.append(begin["ticket"])
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        with self.assertRaises(ApiError) as ctx:
            await broker.get_outcome(PEER, outcome_payload(tickets[0]))
        self.assertEqual(ctx.exception.suffix, "Stale")
        last = json.loads(await broker.get_outcome(PEER, outcome_payload(tickets[-1])))
        self.assertEqual(last["status"], "owned")
        self.assertLessEqual(len(broker._reg._id_to_route), 4)
        self.assertLessEqual(len(broker._reg._outcomes), 16)
        await broker.close()

    async def test_close_owns_jobs(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        await broker.close()
        self.assertIsNone(broker._pending)
        with self.assertRaises(ApiError):
            await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))

    async def test_constants(self):
        self.assertEqual(SERVER_NAME, "org.razer.NagaTransportHandoverCandidate1")
        self.assertEqual(OBJECT_PATH, "/org/razer/NagaTransportHandoverCandidate1")
        self.assertEqual(INTERFACE, "org.razer.NagaTransportHandoverCandidate1")
        self.assertEqual(CONSUMER_NAME, "org.nagacontrol.TransportHandoverCandidate1")


if __name__ == "__main__":
    unittest.main()
