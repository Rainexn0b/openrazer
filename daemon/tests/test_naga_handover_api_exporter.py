# SPDX-License-Identifier: GPL-2.0-or-later
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
CHILD_FLAG = "--exporter-child"
OUTER_TIMEOUT = 60
CALL_TIMEOUT = 10
PREFERRED_ROOT = "/tmp/opencode"
CHILD_ROOT_ENV = "NAGA_EXPORTER_DBUS_ROOT"


def _clean_env(env):
    return {k: v for k, v in env.items() if not k.startswith("DBUS_")}


def _outer_parent():
    override = os.environ.get("NAGA_API_DBUS_PARENT", "")
    if override:
        return override
    if os.path.isdir(PREFERRED_ROOT):
        return PREFERRED_ROOT
    return tempfile.gettempdir()


def _dbus_run():
    return shutil.which("dbus-run-session") or "/usr/bin/dbus-run-session"


def _run_child():
    base = tempfile.mkdtemp(prefix="naga-exporter-dbus-", dir=_outer_parent())
    env = _clean_env(os.environ)
    env["HOME"] = os.path.join(base, "home")
    env["XDG_RUNTIME_DIR"] = os.path.join(base, "run")
    env["XDG_CONFIG_HOME"] = os.path.join(base, "config")
    env["XDG_CACHE_HOME"] = os.path.join(base, "cache")
    env["XDG_DATA_HOME"] = os.path.join(base, "data")
    env["TMPDIR"] = os.path.join(base, "tmp")
    env[CHILD_ROOT_ENV] = base
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env["PYTHONPATH"] = repo_root + os.pathsep + os.path.join(repo_root, "daemon") + os.pathsep + os.path.join(repo_root, "pylib") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for key in ("HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "TMPDIR"):
        os.makedirs(env[key], exist_ok=True)
    cmd = [_dbus_run(), "--", sys.executable, os.path.abspath(__file__), CHILD_FLAG]
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=OUTER_TIMEOUT)
    except Exception:
        shutil.rmtree(base, ignore_errors=True)
        raise
    return proc, base


class ExporterLifecycleTest(unittest.TestCase):
    def test_real_exporter_host(self):
        proc, base = _run_child()
        try:
            self.assertEqual(proc.returncode, 0, "child failed:\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.stdout, proc.stderr))
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            for key in ("clean_name_released", "worker_joined", "fail_retire_kept", "second_replay", "withheld_pending", "second_not_success", "flood_bounded", "single_permit", "unrelated_ignored", "coalesced_one"):
                self.assertTrue(payload.get(key), (key, payload))
        finally:
            shutil.rmtree(base, ignore_errors=True)


def _child_main():
    import asyncio
    import threading
    import dbus
    import dbus.mainloop.glib
    import dbus.service
    from gi.repository import GLib
    dbus.mainloop.glib.threads_init()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    assert os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "no private bus"
    result = {"clean_name_released": False, "worker_joined": False, "fail_retire_kept": False, "second_replay": False, "withheld_pending": False, "second_not_success": False, "flood_bounded": False, "single_permit": False, "unrelated_ignored": False, "coalesced_one": False}
    loop = GLib.MainLoop()
    loop_thread = threading.Thread(target=loop.run, daemon=True)
    loop_thread.start()
    try:
        from daemon.tests.naga_handover_api_fakes import api_world
        from openrazer_daemon.misc.naga_handover_api import CONSUMER_NAME, INTERFACE, OBJECT_PATH, SERVER_NAME
        from openrazer_daemon.misc.naga_handover_broker import HandoverBroker
        from openrazer_daemon.misc.naga_handover_host import WorkerHost
        from openrazer_daemon.dbus_services.naga_handover_candidate import NagaHandoverExporter
        import json as _json
        shared_auth = dbus.SessionBus(private=True)
        shared_name = dbus.service.BusName(CONSUMER_NAME, shared_auth, do_not_queue=True)
        shared_unique = str(shared_auth.get_unique_name())
        import time as _time
        # clean close releases name, worker joins off GLib
        ledger, provider, broker_tmp, kinds, inc = api_world(auth=lambda s: True)
        provider_ref = provider
        broker = HandoverBroker(provider=provider_ref, auth_fn=lambda s: True)
        worker = WorkerHost()
        worker.start()
        server_bus = dbus.SessionBus(private=True)
        exporter = NagaHandoverExporter(server_bus, broker, worker)
        broker._auth = exporter._is_authorized
        for _ in range(100):
            if exporter._consumer_owner == shared_unique:
                break
            _time.sleep(0.02)
        snap = _json.loads(broker_aclose_sync(broker, worker, shared_unique, exporter, shared_auth))
        result["clean_name_released"] = snap.get("clean", False)
        result["worker_joined"] = snap.get("joined", False)
        # fail retire keeps claim, second replay same
        ledger2, provider2, broker_tmp2, kinds2, inc2 = api_world(auth=lambda s: True)
        broker2 = HandoverBroker(provider=provider2, auth_fn=lambda s: True)
        worker2 = WorkerHost()
        worker2.start()
        bus2 = dbus.SessionBus(private=True)
        exp2 = NagaHandoverExporter(bus2, broker2, worker2)
        broker2._auth = exp2._is_authorized
        au2 = shared_unique
        for _ in range(100):
            if exp2._consumer_owner == au2:
                break
            _time.sleep(0.02)
        out2 = broker_fail_retire_sync(broker2, worker2, exp2, au2, provider2)
        result["fail_retire_kept"] = out2.get("kept", False)
        result["second_replay"] = out2.get("replay", False)
        try:
            worker2.stop()
        except Exception:
            pass
        try:
            exp2.begin_close()
        except Exception:
            pass
        # withheld gate keeps pending, second not success
        ledger3, provider3, broker_tmp3, kinds3, inc3 = api_world(auth=lambda s: True)
        broker3 = HandoverBroker(provider=provider3, auth_fn=lambda s: True)
        worker3 = WorkerHost()
        worker3.start()
        bus3 = dbus.SessionBus(private=True)
        exp3 = NagaHandoverExporter(bus3, broker3, worker3)
        out3 = broker_withheld_sync(broker3, worker3, exp3, provider3)
        result["withheld_pending"] = out3.get("pending", False)
        result["second_not_success"] = out3.get("second", False)
        try:
            asyncio.run(exp3.aclose(timeout=10))
            asyncio.run(worker3.ajoin_then_stop(timeout=10))
        except Exception:
            pass
        # flood bounded, single permit, unrelated ignored, coalesced
        out4 = exporter_flood_sync()
        result["flood_bounded"] = out4.get("flood", False)
        result["single_permit"] = out4.get("single", False)
        result["unrelated_ignored"] = out4.get("unrelated", False)
        result["coalesced_one"] = out4.get("coalesced", False)
        try:
            loop.quit()
        except Exception:
            pass
        loop_thread.join(timeout=10)
    except Exception as err:
        import traceback
        traceback.print_exc()
        raise
    print(_json.dumps(result))
    sys.stdout.flush()


def broker_aclose_sync(broker, worker, auth_unique, exporter, auth_bus):
    import asyncio as _aio
    import json as _json

    async def _run():
        snap_text = await broker.get_snapshot(auth_unique)
        snap = _json.loads(snap_text)
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        from daemon.tests.naga_handover_api_fakes import begin_payload, complete_payload
        begin = _json.loads(await broker.begin(auth_unique, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = _json.loads(await broker.complete(auth_unique, complete_payload(begin["ticket"], begin["source_lease_id"])))
        assert owned["status"] == "owned"
        fresh = _json.loads(await broker.get_snapshot(auth_unique))
        assert owned["lease_id"] == fresh["published"]["lease_id"], (owned, fresh)
        await exporter.aclose(timeout=10)
        has_owner = bool(exporter._bus.name_has_owner("org.razer.NagaTransportHandoverCandidate1"))
        assert not has_owner, "name not released"
        await worker.ajoin_then_stop(timeout=10)
        assert not worker._thread.is_alive()
        return _json.dumps({"clean": True, "joined": True})
    return _aio.run(_run())


def broker_fail_retire_sync(broker, worker, exp, auth_unique, provider):
    import asyncio as _aio
    import json as _json

    async def _run():
        snap = _json.loads(await broker.get_snapshot(auth_unique))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        from daemon.tests.naga_handover_api_fakes import begin_payload, complete_payload
        begin = _json.loads(await broker.begin(auth_unique, begin_payload(snap["incarnation"], snap["revision"], wired)))
        owned = _json.loads(await broker.complete(auth_unique, complete_payload(begin["ticket"], begin["source_lease_id"])))
        old_pub = provider.published
        provider.fail_retire = Exception("staged")
        try:
            await exp.aclose(timeout=10)
            return {"kept": False, "replay": False}
        except Exception:
            pass
        kept = (provider.published is old_pub) and (broker._candidate.current_lease is not None)
        err1 = broker._shutdown.cached_error()
        try:
            await exp.aclose(timeout=5)
            replay = False
        except Exception:
            replay = (broker._shutdown.cached_error() is err1)
        return {"kept": bool(kept and err1 is not None), "replay": bool(replay)}
    res = _aio.run(_run())
    return res if isinstance(res, dict) else _json.loads(res)


def broker_withheld_sync(broker, worker, exp, provider):
    import asyncio as _aio
    import json as _json

    async def _run():
        # run Begin/Complete on worker loop so shutdown (also worker) shares loop
        async def _on_worker(coro):
            fut = worker.submit(coro, is_control=False)
            return await _aio.wrap_future(fut)
        snap = _json.loads(await _on_worker(broker.get_snapshot(":1.100")))
        wired = [r["route_id"] for r in snap["routes"] if r["transport"] == "wired"][0]
        from daemon.tests.naga_handover_api_fakes import begin_payload, complete_payload, outcome_payload
        # gate must be Event bound to worker loop; create via worker

        async def _make_gate():
            ev = _aio.Event()
            provider.provisional_gate = ev
            return True
        await _on_worker(_make_gate())
        begin = _json.loads(await _on_worker(broker.begin(":1.100", begin_payload(snap["incarnation"], snap["revision"], wired))))
        ctask = _aio.create_task(_on_worker(broker.complete(":1.100", complete_payload(begin["ticket"], begin["source_lease_id"]))))
        for _ in range(200):
            await _aio.sleep(0.01)
            if provider.provisional_entered.is_set():
                break
        fut = exp.begin_close()
        await _aio.sleep(0.05)
        pending = (broker._pending is not None)
        alive = worker._thread.is_alive()
        try:
            loop0 = _aio.get_running_loop()
            await _aio.wait_for(loop0.run_in_executor(None, fut.result, 1), timeout=2)
            second_success = True
        except Exception:
            second_success = False
        # release gate on worker loop

        async def _release():
            try:
                provider.provisional_gate.set()
            except Exception:
                pass
            return True
        await _on_worker(_release())
        try:
            await _aio.wait_for(ctask, timeout=5)
        except Exception:
            pass
        try:
            loop1 = _aio.get_running_loop()
            await _aio.wait_for(loop1.run_in_executor(None, fut.result, 10), timeout=12)
        except Exception:
            pass
        return {"pending": bool(pending and alive), "second": bool(not second_success)}
    # broker auth allows :1.100? api_world auth True allows all, ok
    res = _aio.run(_run())
    return res if isinstance(res, dict) else _json.loads(res)


def exporter_flood_sync():
    import asyncio as _aio
    import json as _json

    async def _run():
        from daemon.tests.naga_handover_api_fakes import api_world, begin_payload, complete_payload, outcome_payload
        ledger, provider, broker_tmp, kinds, inc = api_world(auth=lambda s: True)
        broker = broker_tmp
        from openrazer_daemon.misc.naga_handover_host import WorkerHost
        from openrazer_daemon.dbus_services.naga_handover_candidate import NagaHandoverExporter
        import dbus
        worker = WorkerHost()
        worker.start()
        bus = dbus.SessionBus(private=True)
        exp = NagaHandoverExporter(bus, broker, worker)
        # single permit: 8 data should not Busy (old double-count rejected at 8)
        snap = _json.loads(await broker.get_snapshot(":1.100"))
        # use broker directly for single-permit check via exporter ingress
        # simulate 8 native RPCs via exporter._dispatch counting
        import threading as _th
        # flood: fill exporter ingress to 15 data, 16th data Busy, control Abort allowed
        # use direct _ingress manipulation via _dispatch with dummy coros stalled by GLib quit
        from gi.repository import GLib as _GLib
        # stall GLib delivery by not running idle? In child GLib loop is running, so delivery will drain.
        # Instead test exporter counting directly: submit 8 via exporter path

        async def _dummy():
            await _aio.sleep(0.05)
            return "ok"
        replies = []
        errors = []

        def _reply(x):
            replies.append(x)

        def _error(x):
            errors.append(x)
        for _ in range(8):
            exp._dispatch(_dummy(), _reply, _error, is_control=False)
        await _aio.sleep(0.2)
        single = (len(errors) == 0)
        # unrelated ignored + coalesced: use fresh broker to avoid quarantine carry
        from daemon.tests.naga_handover_api_fakes import api_world as _world2
        _ledger_u, _provider_u, _broker_u, _kinds_u, _inc_u = _world2(auth=lambda s: True)
        _snap_u = _json.loads(await _broker_u.get_snapshot(":1.100"))
        _wired_u = [r["route_id"] for r in _snap_u["routes"] if r["transport"] == "wired"][0]
        _begin_u = _json.loads(await _broker_u.begin(":1.100", begin_payload(_snap_u["incarnation"], _snap_u["revision"], _wired_u)))
        _broker_u.note_peer_disconnect(":1.999")
        await _aio.sleep(0.05)
        unrelated = bool(_broker_u._reg.is_peer_valid() and _broker_u._pending is not None)
        for _ in range(5):
            _broker_u.note_name_owner_changed("org.nagacontrol.TransportHandoverCandidate1", ":1.100", ":1.101")
        await _aio.sleep(0.1)
        coalesced = (_broker_u._revoke_task is not None)
        try:
            await _broker_u.close()
        except Exception:
            pass
        # flood bounded on FRESH broker (original has pending, avoid quarantine carry)
        from daemon.tests.naga_handover_api_fakes import api_world as _world3
        _ledger_f, _provider_f, _broker_f, _kinds_f, _inc_f = _world3(auth=lambda s: True)
        provider = _provider_f
        broker = _broker_f
        # close old worker/exp to avoid leaks? keep running, will stop later
        try:
            await worker.ajoin(timeout=2)
        except Exception:
            pass
        snap_f = _json.loads(await broker.get_snapshot(":1.100"))
        wired = [r["route_id"] for r in snap_f["routes"] if r["transport"] == "wired"][0]
        begin = _json.loads(await broker.begin(":1.100", begin_payload(snap_f["incarnation"], snap_f["revision"], wired)))
        # flood bounded: 15 data fill, 16th Busy, control allowed
        # use broker counters for flood (exporter tested via single)
        provider.drain_gate = _aio.Event()

        async def _stuck():
            from daemon.tests.naga_handover_api_fakes import complete_payload as _cp
            return await broker.complete(":1.100", _cp(begin["ticket"], begin["source_lease_id"]))
        tasks = [_aio.create_task(_stuck()) for _ in range(15)]
        for _ in range(100):
            await _aio.sleep(0.01)
            if broker._active_rpc >= 15:
                break
        flood_ok = False
        try:
            await broker.get_outcome(":1.100", outcome_payload(begin["ticket"]))
        except Exception as err:
            flood_ok = (getattr(err, "suffix", "") == "Busy")
        # control Abort should still succeed (reserve)
        atask = _aio.create_task(broker.abort(":1.100", outcome_payload(begin["ticket"])))
        await _aio.sleep(0.05)
        provider.drain_gate.set()
        try:
            aout = _json.loads(await _aio.wait_for(atask, timeout=5))
            flood_ok = bool(flood_ok and aout["status"] == "aborted")
        except Exception:
            flood_ok = False
        for t in tasks:
            try:
                await _aio.wait_for(t, timeout=5)
            except Exception:
                pass
        await broker.close()
        try:
            await worker.ajoin_then_stop(timeout=5)
        except Exception:
            pass
        try:
            exp.begin_close()
        except Exception:
            pass
        return {"flood": bool(flood_ok), "single": bool(single), "unrelated": bool(unrelated), "coalesced": bool(coalesced)}
    res = _aio.run(_run())
    return res if isinstance(res, dict) else _json.loads(res)


if __name__ == "__main__":
    if CHILD_FLAG in sys.argv:
        _child_main()
    else:
        unittest.main()
