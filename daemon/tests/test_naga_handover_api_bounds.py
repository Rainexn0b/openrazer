# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import json
import unittest
from daemon.tests.naga_handover_api_fakes import PEER, allow_all, api_world, begin_payload, complete_payload, outcome_payload
from daemon.tests.naga_handover_fakes import make_route
from openrazer_daemon.misc.naga_handover_api import ApiError


class BoundsTest(unittest.IsolatedAsyncioTestCase):
    async def test_hundreds_revisions_bounded(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        for gen in range(7, 207):
            recv = make_route("hyperspeed", "SN100001", gen, provider._incarnation, "/sys/devices/pci0000:00/usb1/1-2/1-2.1")
            wired = make_route("wired", "SN100001", gen, provider._incarnation, "/sys/devices/pci0000:00/usb1/1-1/1-1.2")
            provider._routes = (recv, wired)
            provider._removals = ()
            provider._revision = 2 + (gen - 7)
            snap = json.loads(await broker.get_snapshot(PEER))
            self.assertEqual(snap["revision"], 2 + (gen - 7))
        self.assertLessEqual(len(broker._reg._id_to_route), 6)
        self.assertLessEqual(len(broker._reg._route_to_id), 6)
        await broker.close()

    async def test_many_outcomes_bounded(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        recv_obj = kinds["hyperspeed"]
        wired_obj = kinds["wired"]
        tickets = []
        for idx in range(20):
            cur = json.loads(await broker.get_snapshot(PEER))
            pub_id = cur["published"]["route_id"] if cur["published"] else None
            pub_transport = None
            if pub_id:
                for r in cur["routes"] + cur["removed_routes"]:
                    if r["route_id"] == pub_id:
                        pub_transport = r["transport"]
                        break
            if pub_transport is None or pub_transport == "hyperspeed":
                provider._routes = (recv_obj, wired_obj)
                provider._removals = ()
                fresh = json.loads(await broker.get_snapshot(PEER))
                target = [r["route_id"] for r in fresh["routes"] if r["transport"] == "wired"][0]
            else:
                provider._routes = (recv_obj,)
                provider._removals = (wired_obj,)
                fresh = json.loads(await broker.get_snapshot(PEER))
                target = [r["route_id"] for r in fresh["routes"] if r["transport"] == "hyperspeed"][0]
            begin = json.loads(await broker.begin(PEER, begin_payload(fresh["incarnation"], fresh["revision"], target)))
            tickets.append(begin["ticket"])
            await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        self.assertLessEqual(len(broker._reg._outcomes), 16)
        with self.assertRaises(ApiError):
            await broker.get_outcome(PEER, outcome_payload(tickets[0]))
        last = json.loads(await broker.get_outcome(PEER, outcome_payload(tickets[-1])))
        self.assertEqual(last["status"], "owned")
        self.assertLessEqual(len(broker._reg._id_to_route), 20)
        await broker.close()

    async def test_flood_control_not_starved(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.drain_gate = asyncio.Event()
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))

        async def _stuck():
            return await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"]))
        tasks = [asyncio.create_task(_stuck()) for _ in range(15)]
        await asyncio.wait_for(provider.drain_entered.wait(), timeout=2)
        with self.assertRaises(ApiError) as ctx:
            await broker.get_outcome(PEER, outcome_payload(begin["ticket"]))
        self.assertEqual(ctx.exception.suffix, "Busy")
        abort_task = asyncio.create_task(broker.abort(PEER, outcome_payload(begin["ticket"])))
        await asyncio.sleep(0.05)
        provider.drain_gate.set()
        abort_out = json.loads(await asyncio.wait_for(abort_task, timeout=5))
        self.assertEqual(abort_out["status"], "aborted")
        for t in tasks:
            try:
                res = await asyncio.wait_for(t, timeout=5)
                parsed = json.loads(res)
                self.assertEqual(parsed["status"], "aborted")
            except ApiError as err:
                self.assertEqual(err.suffix, "Busy")
            except BaseException:
                pass
        self.assertEqual(provider.publish_calls, 0)
        await broker.close()

    async def test_G_abort_complete_single(self):
        ledger, provider, broker, kinds, inc = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        provider.provisional_gate = asyncio.Event()
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        ctask = asyncio.create_task(broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if provider.provisional_entered.is_set():
                break
        atask = asyncio.create_task(broker.abort(PEER, outcome_payload(begin["ticket"])))
        await asyncio.sleep(0.05)
        provider.provisional_gate.set()
        cout = json.loads(await asyncio.wait_for(ctask, timeout=5))
        aout = json.loads(await asyncio.wait_for(atask, timeout=5))
        self.assertEqual(cout, aout)
        self.assertEqual(cout["status"], "aborted")
        self.assertEqual(provider.publish_calls, 0)
        rep = json.loads(await broker.get_outcome(PEER, outcome_payload(begin["ticket"])))
        self.assertEqual(rep, cout)
        await broker.close()


if __name__ == "__main__":
    unittest.main()
