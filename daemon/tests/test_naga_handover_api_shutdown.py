# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import json
import threading
import unittest
from daemon.tests.naga_handover_api_fakes import PEER, allow_all, api_world, begin_payload, complete_payload
from openrazer_daemon.misc.naga_handover_host import WorkerHost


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


class WorkerShutdownTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_refuses_live_child_then_succeeds(self):
        loop, recs, old = _loop_records()
        worker = WorkerHost()
        worker.start()
        child = {}

        async def _outer():
            async def _child():
                await asyncio.sleep(10)
                return "done"

            inner = asyncio.get_running_loop().create_task(_child())
            child["task"] = inner
            return await asyncio.shield(inner)

        async def _cleanup_inner():
            inner = child.get("task")
            if inner is not None and not inner.done():
                inner.cancel()
                try:
                    await inner
                except BaseException:
                    pass
            return True

        try:
            fut = worker.submit(_outer())
            await asyncio.sleep(0.2)
            try:
                fut.cancel()
            except Exception:
                pass
            await asyncio.sleep(0.2)
            self.assertEqual(worker.pending_count(), 0)
            inner = child.get("task")
            self.assertIsNotNone(inner)
            self.assertFalse(inner.done())
            # Sync stop must refuse before destructive hooks.
            orig_join = worker._thread.join
            orig_close = worker._loop.close
            calls = []
            worker._thread.join = lambda *a, **k: calls.append("join") or orig_join(*a, **k)
            worker._loop.close = lambda *a, **k: calls.append("close") or orig_close(*a, **k)
            try:
                with self.assertRaises(RuntimeError):
                    worker.stop()
            finally:
                try:
                    worker._thread.join = orig_join
                except Exception:
                    pass
                try:
                    worker._loop.close = orig_close
                except Exception:
                    pass
            self.assertNotIn("join", calls)
            self.assertNotIn("close", calls)
            self.assertTrue(worker._thread.is_alive())
            # Control channel stays open for release while data blocked.
            with self.assertRaises(Exception):
                worker.submit(_cleanup_inner(), is_control=False)
            cfut = worker.submit(_cleanup_inner(), is_control=True)
            cfut.result(timeout=5)
            await asyncio.sleep(0.1)
            self.assertTrue(inner.done())
            ok = await worker.ajoin_then_stop(timeout=5)
            self.assertTrue(ok is None or ok is True)
            self.assertFalse(worker._thread.is_alive())
        finally:
            try:
                inner = child.get("task")
                if inner is not None and not inner.done():
                    worker._loop.call_soon_threadsafe(inner.cancel)
            except Exception:
                pass
            try:
                await worker.ajoin_then_stop(timeout=2)
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_ajoin_then_stop_prefers_async(self):
        loop, recs, old = _loop_records()
        worker = WorkerHost()
        worker.start()
        try:

            async def _quick():
                await asyncio.sleep(0.01)
                return "ok"

            fut = worker.submit(_quick())
            ok = await worker.ajoin(timeout=5)
            self.assertTrue(ok)
            await worker.ajoin_then_stop(timeout=5)
            self.assertFalse(worker._thread.is_alive())
        finally:
            try:
                await worker.ajoin_then_stop(timeout=2)
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])


class ExporterCloseTest(unittest.IsolatedAsyncioTestCase):
    def _fake_exporter(self, worker, broker, gate=None, ingress=0):
        from openrazer_daemon.dbus_services import naga_handover_candidate as mod
        exp = object.__new__(mod.NagaHandoverExporter)
        exp._guard = threading.Lock()
        exp._broker = broker
        exp._worker = worker
        exp._bus = object()
        exp._consumer_owner = None
        exp._closing = False
        exp._ingress = ingress
        exp._drained = threading.Event()
        if ingress <= 0:
            exp._drained.set()
        else:
            exp._drained.clear()
        exp._close_future = None
        exp._close_error = None
        exp._close_done = False
        exp._match_removed = True
        exp._object_removed = True
        exp._name_released = True
        exp._bus_name = None
        return exp

    async def test_timeout_does_not_cancel_and_later_joins(self):
        loop, recs, old = _loop_records()
        worker = WorkerHost()
        worker.start()

        async def _make_gate():
            return asyncio.Event()

        gate_fut = worker.submit(_make_gate(), is_control=True)
        gate = gate_fut.result(timeout=5)

        async def _release_gate():
            try:
                gate.set()
            except Exception:
                pass
            return True

        class _Broker:
            async def aclose(self):
                await gate.wait()
                return None

            def note_name_owner_changed(self, *a):
                return None

        broker = _Broker()
        exp = self._fake_exporter(worker, broker)
        try:
            with self.assertRaises(RuntimeError) as ctx:
                await exp.aclose(timeout=0.05)
            self.assertIn("pending", str(ctx.exception))
            fut = exp._close_future
            self.assertIsNotNone(fut)
            self.assertFalse(fut.cancelled())
            self.assertFalse(fut.done())
            rel = worker.submit(_release_gate(), is_control=True)
            rel.result(timeout=5)
            await exp.aclose(timeout=5)
            self.assertTrue(fut.done())
            self.assertFalse(fut.cancelled())
        finally:
            try:
                rel2 = worker.submit(_release_gate(), is_control=True)
                rel2.result(timeout=2)
            except Exception:
                pass
            try:
                await exp.aclose(timeout=2)
            except Exception:
                pass
            try:
                await worker.ajoin_then_stop(timeout=5)
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_heartbeat_not_blocked_while_drained(self):
        loop, recs, old = _loop_records()
        worker = WorkerHost()
        worker.start()

        class _Broker:
            async def aclose(self):
                return None

            def note_name_owner_changed(self, *a):
                return None

        broker = _Broker()
        exp = self._fake_exporter(worker, broker, ingress=1)
        exp._drained.clear()
        beats = []

        async def _beat():
            for _ in range(20):
                beats.append(1)
                await asyncio.sleep(0.01)

        beat_task = asyncio.create_task(_beat())
        try:
            with self.assertRaises(RuntimeError):
                await exp.aclose(timeout=0.05)
            await asyncio.sleep(0.05)
        finally:
            try:
                beat_task.cancel()
            except Exception:
                pass
            try:
                await asyncio.wait_for(beat_task, timeout=1.0)
            except BaseException:
                pass
            with exp._guard:
                exp._ingress = 0
                try:
                    exp._drained.set()
                except Exception:
                    pass
            try:
                await exp.aclose(timeout=2)
            except Exception:
                pass
            try:
                await worker.ajoin_then_stop(timeout=5)
            except Exception:
                pass
            await _settle(loop, old)
        self.assertGreaterEqual(len(beats), 3)
        self.assertEqual(recs, [])

    async def test_two_waiter_cancels_still_join(self):
        loop, recs, old = _loop_records()
        worker = WorkerHost()
        worker.start()

        async def _make_gate():
            return asyncio.Event()

        gate_fut = worker.submit(_make_gate(), is_control=True)
        gate = gate_fut.result(timeout=5)

        async def _release_gate():
            try:
                gate.set()
            except Exception:
                pass
            return True

        class _Broker:
            async def aclose(self):
                await gate.wait()
                return None

            def note_name_owner_changed(self, *a):
                return None

        broker = _Broker()
        exp = self._fake_exporter(worker, broker)
        try:
            t1 = asyncio.create_task(exp.aclose(timeout=5))
            t2 = asyncio.create_task(exp.aclose(timeout=5))
            await asyncio.sleep(0.05)
            t1.cancel()
            t2.cancel()
            for t in (t1, t2):
                try:
                    await t
                except BaseException:
                    pass
            self.assertFalse(exp._close_future.cancelled())
            rel = worker.submit(_release_gate(), is_control=True)
            rel.result(timeout=5)
            await exp.aclose(timeout=5)
        finally:
            try:
                rel2 = worker.submit(_release_gate(), is_control=True)
                rel2.result(timeout=2)
            except Exception:
                pass
            try:
                await exp.aclose(timeout=2)
            except Exception:
                pass
            try:
                await worker.ajoin_then_stop(timeout=5)
            except Exception:
                pass
            await _settle(loop, old)
        self.assertEqual(recs, [])


class BrokerShutdownTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_retire_keeps_and_replays_same(self):
        loop, recs, old = _loop_records()
        _, provider, broker, kinds, _ = api_world(auth=allow_all)
        snap = json.loads(await broker.get_snapshot(PEER))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        begin = json.loads(await broker.begin(PEER, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = json.loads(await broker.complete(PEER, complete_payload(begin["ticket"], begin["source_lease_id"])))
        self.assertEqual(owned["status"], "owned")
        old_pub = provider.published
        provider.fail_retire = Exception("staged")
        try:
            with self.assertRaises(Exception):
                await broker.aclose()
            err1 = broker._shutdown.cached_error()
            self.assertIsNotNone(err1)
            self.assertIs(provider.published, old_pub)
            self.assertIsNotNone(broker._candidate.current_lease)
            with self.assertRaises(Exception) as ctx2:
                await broker.aclose()
            self.assertIs(broker._shutdown.cached_error(), err1)
            self.assertIs(ctx2.exception, err1)
        finally:
            await _settle(loop, old)
        self.assertEqual(recs, [])

    async def test_gated_provisional_no_publish(self):
        loop, recs, old = _loop_records()
        _, provider, broker, kinds, _ = api_world(auth=allow_all)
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
        provider.provisional_gate.set()
        try:
            await asyncio.wait_for(closer, timeout=5)
        except BaseException:
            pass
        try:
            await asyncio.wait_for(comp, timeout=5)
        except BaseException:
            pass
        self.assertEqual(provider.publish_calls, 0)
        try:
            await broker.close()
        except Exception:
            pass
        for t in (comp, closer):
            try:
                if not t.done():
                    t.cancel()
            except Exception:
                pass
            try:
                await asyncio.wait_for(t, timeout=2)
            except BaseException:
                pass
        await _settle(loop, old)
        self.assertEqual(recs, [])
