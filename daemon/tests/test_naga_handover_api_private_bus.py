# SPDX-License-Identifier: GPL-2.0-or-later
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
CHILD_FLAG = "--dbus-child"
OUTER_TIMEOUT = 60
CALL_TIMEOUT = 10
LOOP_JOIN_TIMEOUT = 10
PREFERRED_ROOT = "/tmp/opencode"
CHILD_ROOT_ENV = "NAGA_API_DBUS_ROOT"
PARENT_OVERRIDE_ENV = "NAGA_API_DBUS_PARENT"


def _clean_env(env):
    return {k: v for k, v in env.items() if not k.startswith("DBUS_")}


def _outer_parent():
    override = os.environ.get(PARENT_OVERRIDE_ENV, "")
    if override:
        return override
    if os.path.isdir(PREFERRED_ROOT):
        return PREFERRED_ROOT
    return tempfile.gettempdir()


def _dbus_run():
    return shutil.which("dbus-run-session") or "/usr/bin/dbus-run-session"


def _run_child():
    base = tempfile.mkdtemp(prefix="naga-api-dbus-", dir=_outer_parent())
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


class PrivateBusApiTest(unittest.TestCase):
    def test_private_bus_handover(self):
        proc, base = _run_child()
        try:
            self.assertEqual(proc.returncode, 0, "child failed:\nSTDOUT:\n%s\nSTDERR:\n%s" % (proc.stdout, proc.stderr))
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertTrue(payload.get("snapshot_ok"), payload)
            self.assertTrue(payload.get("unauthorized_denied"), payload)
            self.assertTrue(payload.get("begin_awaiting"), payload)
            self.assertTrue(payload.get("no_activate_before_ack"), payload)
            self.assertTrue(payload.get("owned_ok"), payload)
            self.assertTrue(payload.get("replay_ok"), payload)
            self.assertTrue(payload.get("abort_historical_ok"), payload)
            self.assertTrue(payload.get("noop_blocked"), payload)
            self.assertTrue(payload.get("glib_stopped"), payload)
            self.assertTrue(payload.get("isolated"), payload)
        finally:
            shutil.rmtree(base, ignore_errors=True)


def _child_main():
    import threading
    import dbus
    import dbus.mainloop.glib
    import dbus.service
    from gi.repository import GLib
    dbus.mainloop.glib.threads_init()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    assert os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "private bus address missing; no fallback allowed"
    tmpbase = os.environ.get("TMPDIR", "")
    expected = os.environ.get(CHILD_ROOT_ENV, "")
    assert tmpbase and expected and tmpbase.startswith(expected), (tmpbase, expected)
    result = {"snapshot_ok": False, "unauthorized_denied": False, "begin_awaiting": False, "no_activate_before_ack": False, "owned_ok": False, "replay_ok": False, "abort_historical_ok": False, "noop_blocked": False, "glib_stopped": False, "isolated": False}
    result["isolated"] = bool(tmpbase.startswith(expected))
    buses = []
    owned_names = []
    loop = GLib.MainLoop()
    loop_thread = threading.Thread(target=loop.run, daemon=True)
    loop_thread.start()
    worker = None
    exporter = None
    server_bus = None
    try:
        from daemon.tests.naga_handover_api_fakes import api_world
        from openrazer_daemon.misc.naga_handover_api import CONSUMER_NAME, INTERFACE, OBJECT_PATH, SERVER_NAME
        from openrazer_daemon.misc.naga_handover_broker import HandoverBroker
        from openrazer_daemon.misc.naga_handover_host import WorkerHost
        from openrazer_daemon.dbus_services.naga_handover_candidate import NagaHandoverExporter
        ledger, provider, broker_tmp, kinds, inc = api_world(auth=lambda s: True)
        provider_ref = provider
        broker = HandoverBroker(provider=provider_ref, auth_fn=lambda s: True)
        worker = WorkerHost()
        worker.start()
        server_bus = dbus.SessionBus(private=True)
        buses.append(server_bus)
        exporter = NagaHandoverExporter(server_bus, broker, worker)
        broker._auth = exporter._is_authorized
        auth_bus = dbus.SessionBus(private=True)
        buses.append(auth_bus)
        unauth_bus = dbus.SessionBus(private=True)
        buses.append(unauth_bus)
        auth_name = dbus.service.BusName(CONSUMER_NAME, auth_bus, do_not_queue=True)
        owned_names.append(auth_name)
        auth_unique = str(auth_bus.get_unique_name())
        for _ in range(100):
            if exporter._consumer_owner == auth_unique:
                break
            import time
            time.sleep(0.02)
        assert exporter._consumer_owner == auth_unique, (exporter._consumer_owner, auth_unique)
        obj_u = unauth_bus.get_object(SERVER_NAME, OBJECT_PATH)
        iface_u = dbus.Interface(obj_u, INTERFACE)
        try:
            iface_u.GetSnapshot(timeout=CALL_TIMEOUT)
            raise AssertionError("unauthorized must be denied")
        except dbus.DBusException as err:
            assert "Unauthorized" in str(err.get_dbus_name()), str(err.get_dbus_name())
            result["unauthorized_denied"] = True
        obj = auth_bus.get_object(SERVER_NAME, OBJECT_PATH)
        iface = dbus.Interface(obj, INTERFACE)
        snap_text = str(iface.GetSnapshot(timeout=CALL_TIMEOUT))
        snap = json.loads(snap_text)
        assert snap["schema_version"] == 1 and len(snap["routes"]) == 2, snap
        assert snap["published"] is not None, snap
        result["snapshot_ok"] = True
        wired = [r for r in snap["routes"] if r["transport"] == "wired"][0]
        begin_req = json.dumps({"schema_version": 1, "incarnation": snap["incarnation"], "revision": snap["revision"], "target_route_id": wired["route_id"]})
        begin_text = str(iface.Begin(begin_req, timeout=CALL_TIMEOUT))
        begin = json.loads(begin_text)
        assert begin["phase"] == "awaiting_cleanup", begin
        result["begin_awaiting"] = True
        assert provider_ref.drain_calls == 0 and provider_ref.publish_calls == 0, (provider_ref.drain_calls, provider_ref.publish_calls)
        result["no_activate_before_ack"] = True
        outcome_req = json.dumps({"schema_version": 1, "ticket": begin["ticket"]})
        pending_out = json.loads(str(iface.GetOutcome(outcome_req, timeout=CALL_TIMEOUT)))
        assert pending_out["status"] == "awaiting_cleanup", pending_out
        complete_req = json.dumps({"schema_version": 1, "ticket": begin["ticket"], "source_lease_id": begin["source_lease_id"], "cleanup_complete": True})
        owned_text = str(iface.Complete(complete_req, timeout=CALL_TIMEOUT))
        owned = json.loads(owned_text)
        assert owned["status"] == "owned" and owned["remapping_ready"] is False, owned
        assert owned["lease_id"] is not None and owned["error_code"] is None, owned
        assert provider_ref.publish_calls == 1, provider_ref.publish_calls
        result["owned_ok"] = True
        replay = str(iface.Complete(complete_req, timeout=CALL_TIMEOUT))
        assert replay == owned_text, (replay, owned_text)
        assert provider_ref.publish_calls == 1, provider_ref.publish_calls
        result["replay_ok"] = True
        outcome2 = str(iface.GetOutcome(outcome_req, timeout=CALL_TIMEOUT))
        assert outcome2 == owned_text, (outcome2, owned_text)
        abort_out = str(iface.Abort(outcome_req, timeout=CALL_TIMEOUT))
        assert abort_out == owned_text, (abort_out, owned_text)
        assert provider_ref.publish_calls == 1, provider_ref.publish_calls
        result["abort_historical_ok"] = True
        try:
            iface.Begin(begin_req, timeout=CALL_TIMEOUT)
            raise AssertionError("noop must be blocked")
        except dbus.DBusException as err:
            assert "InvalidRequest" in str(err.get_dbus_name()), str(err.get_dbus_name())
            result["noop_blocked"] = True
    finally:
        try:
            owned_names.clear()
        except Exception:
            pass
        try:
            loop.quit()
        except Exception:
            pass
        loop_thread.join(timeout=LOOP_JOIN_TIMEOUT)
        result["glib_stopped"] = not loop_thread.is_alive()
        try:
            if exporter is not None:
                exporter.close()
        except Exception:
            pass
        try:
            if worker is not None:
                worker.stop()
        except Exception:
            pass
        for bus in buses:
            try:
                bus.close()
            except Exception:
                pass
        buses.clear()
        import gc
        gc.collect()
    print(json.dumps(result))
    sys.stdout.flush()


if __name__ == "__main__":
    if CHILD_FLAG in sys.argv:
        _child_main()
    else:
        unittest.main()
