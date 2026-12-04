# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import threading
from openrazer_daemon.misc import naga_handover_identity as _ident
from openrazer_daemon.misc.naga_handover_api import ApiError, CONSUMER_NAME, MAX_PENDING, NOOP_TEXT, SCHEMA_VERSION, decode_begin_request, decode_complete_request, decode_outcome_request, dumps_strict, mint_hex32
from openrazer_daemon.misc.naga_handover_candidate import NagaHandoverCandidate
from openrazer_daemon.misc.naga_handover_ports import CleanupAck, HandoverBlocked, HandoverBusy, HandoverQuarantined, HandoverStale
from openrazer_daemon.misc.naga_handover_registry import TokenRegistry
from openrazer_daemon.misc.naga_handover_shutdown import ShutdownOwner
from openrazer_daemon.misc.naga_handover_transaction import GuardedProvider, RemoteRemappingOwner, await_first, ensure_finalizer
DATA_LIMIT = MAX_PENDING - 1


class HandoverBroker:
    def __init__(self, *, provider, auth_fn):
        self._inner = provider
        self._auth = auth_fn
        self._reg = TokenRegistry()
        self._remote = RemoteRemappingOwner()
        self._guarded = GuardedProvider(provider, self)
        try:
            cur = provider.verified_snapshot().published
        except Exception:
            cur = None
        self._candidate = NagaHandoverCandidate(current=cur, remapping=self._remote, provider=self._guarded)
        try:
            obj = provider.verified_snapshot().incarnation
        except Exception:
            obj = object()
        with self._reg._lock:
            self._reg._incarnation_obj = obj
        self._pending = None
        self._active_rpc = 0
        self._worker_loop = None
        self._shared_lock = threading.Lock()
        self._revoke_task = None
        self._revoke_ticket = None
        self._shutdown = ShutdownOwner()
        self._closing = False

    def _check_auth(self, sender):
        try:
            loop = asyncio.get_running_loop()
            with self._shared_lock:
                if self._worker_loop is None:
                    self._worker_loop = loop
        except Exception:
            pass
        try:
            ok = bool(self._auth(sender))
        except Exception:
            ok = False
        if not ok:
            raise ApiError("Unauthorized")

    def _enter_rpc(self, is_control=False):
        if self._closing or self._shutdown.is_closing():
            raise ApiError("Unavailable")
        limit = MAX_PENDING if is_control else DATA_LIMIT
        if self._active_rpc >= limit:
            raise ApiError("Busy")
        self._active_rpc += 1

    def _exit_rpc(self):
        self._active_rpc = max(0, self._active_rpc - 1)

    def _snapshot_wire(self):
        return self._reg.snapshot_wire(self._guarded, self._candidate, self._remote)

    def _note_owner_changed_sync(self, new_owner):
        with self._reg._lock:
            self._reg._consumer_generation += 1
            self._reg._consumer_owner = new_owner if new_owner else None
            self._reg._peer_valid = False
            has_pending = self._reg._active_ticket is not None
            active_ticket = self._reg._active_ticket
            if has_pending:
                self._reg._quarantined = True
            gen = self._reg._consumer_generation
        if has_pending:
            with self._shared_lock:
                loop = self._worker_loop
                if getattr(self, "_revoke_ticket", None) == active_ticket:
                    need = False
                else:
                    need = True
                    self._revoke_ticket = active_ticket
            if need and loop is not None:
                try:
                    loop.call_soon_threadsafe(self._schedule_revoke)
                except Exception:
                    pass
        return gen

    def _schedule_revoke(self):
        try:
            loop = asyncio.get_running_loop()
        except Exception:
            return
        if self._revoke_task is not None and not self._revoke_task.done():
            return
        self._revoke_task = loop.create_task(self._async_revoke())

    async def _async_revoke(self):
        try:
            self._candidate.invalidate()
        except Exception:
            pass
        try:
            self._remote.fail_gate(HandoverQuarantined("handover quarantined"))
        except Exception:
            pass

    def note_name_owner_changed(self, name, old_owner, new_owner):
        if name != CONSUMER_NAME:
            return
        try:
            new_s = str(new_owner) if str(new_owner) else None
        except Exception:
            new_s = None
        self._note_owner_changed_sync(new_s)

    def note_peer_disconnect(self, sender):
        try:
            s = str(sender)
        except Exception:
            return
        cap = self._reg.get_active_cap()
        if cap is None:
            return
        if cap.get("peer") != s:
            return
        self._note_owner_changed_sync(None)

    async def get_snapshot(self, sender):
        self._check_auth(sender)
        self._enter_rpc(is_control=False)
        try:
            wire, _ = self._snapshot_wire()
            return dumps_strict(wire)
        finally:
            self._exit_rpc()

    async def begin(self, sender, payload):
        self._check_auth(sender)
        self._enter_rpc(is_control=False)
        task = None
        ticket_hex = None
        try:
            req = decode_begin_request(payload)
            wire, snap = self._snapshot_wire()
            if req["incarnation"] != self._reg.get_incarnation_hex():
                raise ApiError("Stale")
            if req["revision"] != snap.revision:
                raise ApiError("Stale")
            if self._reg.is_quarantined() or snap.quarantined or self._candidate.quarantined:
                raise ApiError("Quarantined")
            if self._pending is not None or self._reg.get_active_cap() is not None:
                raise ApiError("Busy")
            target = self._reg._id_to_route.get(req["target_route_id"])
            if target is None:
                raise ApiError("InvalidRequest")
            if not any(target == item for item in snap.routes):
                raise ApiError("InvalidRequest")
            try:
                best = _ident.highest_priority(list(snap.routes))
            except Exception:
                raise ApiError("InvalidRequest") from None
            if target != best:
                raise ApiError("InvalidRequest")
            if snap.published is not None:
                pub_route = snap.published.route
                if not any(pub_route == item for item in list(snap.routes) + list(snap.removals)):
                    raise ApiError("Unavailable")
                if self._candidate.current_lease is not None and pub_route == target and snap.published is self._candidate.current_lease:
                    raise ApiError("InvalidRequestNoop", NOOP_TEXT)
            elif self._candidate.current_lease is not None:
                raise ApiError("Stale")
            ticket_hex = mint_hex32()
            while ticket_hex in self._reg._id_to_route or ticket_hex in self._reg._id_to_lease or self._reg.fetch_meta(ticket_hex):
                ticket_hex = mint_hex32()
            source_id = self._reg.lease_id(self._candidate.current_lease)
            with self._reg._lock:
                gen = self._reg._consumer_generation
                incarn_hex = self._reg._incarnation_hex
                incarn_obj = self._reg._incarnation_obj
            self._remote.reset()
            self._remote.invalidated = False
            self._reg.set_active_cap(peer=sender, generation=gen, ticket=ticket_hex, incarnation_hex=incarn_hex, incarnation_obj=incarn_obj, target_id=req["target_route_id"], source_id=source_id, target_obj=target, old_lease=self._candidate.current_lease)
            self._pending = {"ticket": ticket_hex, "source_id": source_id, "target_id": req["target_route_id"], "revision": snap.revision, "incarnation": incarn_hex, "incarnation_obj": incarn_obj, "peer": sender, "generation": gen, "phase": "awaiting_cleanup", "target": target, "old_lease": self._candidate.current_lease, "finalizer": None, "abort_requested": False}
            task = asyncio.get_running_loop().create_task(self._candidate.request_handover(target))
            self._pending["task"] = task
            from openrazer_daemon.misc.naga_handover_transaction import check_early_task
            which = await asyncio.wait_for(await_first(task, self._remote.cleanup_entered), timeout=5)
            if which == "task":
                await check_early_task(self, task, ticket_hex)
            reply = {"schema_version": SCHEMA_VERSION, "ticket": ticket_hex, "incarnation": incarn_hex, "revision": snap.revision, "source_lease_id": source_id, "target_route_id": req["target_route_id"], "phase": "awaiting_cleanup"}
            return dumps_strict(reply)
        except ApiError:
            if ticket_hex is not None and self._pending is not None and "task" not in self._pending:
                self._pending = None
                self._reg.clear_active_cap()
            raise
        except (asyncio.TimeoutError, TimeoutError):
            if task is not None:
                try:
                    self._candidate.invalidate()
                except Exception:
                    pass
                try:
                    self._remote.fail_gate(HandoverStale("stale handover"))
                except Exception:
                    pass
                try:
                    await asyncio.shield(task)
                except BaseException:
                    pass
                if self._pending is not None and self._pending.get("ticket") == ticket_hex:
                    self._pending = None
                    self._reg.clear_active_cap()
            raise ApiError("Unavailable") from None
        except asyncio.CancelledError:
            if task is not None:
                try:
                    self._candidate.invalidate()
                except Exception:
                    pass
                try:
                    self._remote.fail_gate(HandoverStale("stale handover"))
                except Exception:
                    pass
                try:
                    await asyncio.shield(task)
                except BaseException:
                    pass
                if self._pending is not None and self._pending.get("ticket") == ticket_hex:
                    try:
                        done = task.done() if task is not None else True
                    except Exception:
                        done = True
                    if done:
                        self._pending = None
                        self._reg.clear_active_cap()
            raise
        finally:
            self._exit_rpc()

    async def complete(self, sender, payload):
        self._check_auth(sender)
        self._enter_rpc(is_control=False)
        try:
            req = decode_complete_request(payload)
            ticket_hex = req["ticket"]
            cached, _ = self._reg.fetch_outcome(ticket_hex)
            if cached is not None:
                validated = self._reg.validate_complete(sender, ticket_hex, req["source_lease_id"])
                return dumps_strict(validated)
            pending = self._pending
            if pending is None or pending["ticket"] != ticket_hex:
                raise ApiError("Stale")
            if sender != pending["peer"]:
                raise ApiError("Stale")
            with self._reg._lock:
                if pending["generation"] != self._reg._consumer_generation:
                    raise ApiError("Stale")
            if req["source_lease_id"] != pending["source_id"]:
                raise ApiError("Stale")
            pending["phase"] = "in_progress"
            ack = CleanupAck(ticket=self._remote._ticket, lease=self._remote._lease)
            if pending["old_lease"] is not None and ack.lease is not pending["old_lease"]:
                try:
                    self._candidate.invalidate()
                except Exception:
                    pass
                self._remote.fail_gate(HandoverQuarantined("handover quarantined"))
                self._reg.set_quarantined()
                raise ApiError("Stale")
            self._remote.deliver_ack(ack)
            fin = ensure_finalizer(self, pending)
            try:
                outcome = await asyncio.shield(fin)
            except asyncio.CancelledError:
                raise
            return dumps_strict(outcome)
        finally:
            self._exit_rpc()

    async def get_outcome(self, sender, payload):
        self._check_auth(sender)
        self._enter_rpc(is_control=False)
        try:
            req = decode_outcome_request(payload)
            ticket_hex = req["ticket"]
            cached, _ = self._reg.fetch_outcome(ticket_hex)
            if cached is not None:
                validated = self._reg.validate_query(sender, ticket_hex)
                return dumps_strict(validated)
            pending = self._pending
            if pending is not None and pending["ticket"] == ticket_hex:
                if sender != pending["peer"]:
                    raise ApiError("Stale")
                with self._reg._lock:
                    if pending["generation"] != self._reg._consumer_generation:
                        raise ApiError("Stale")
                status = "awaiting_cleanup" if pending["phase"] == "awaiting_cleanup" else "in_progress"
                outcome = self._reg.make_outcome(ticket=ticket_hex, status=status, incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
                return dumps_strict(outcome)
            raise ApiError("Stale")
        finally:
            self._exit_rpc()

    async def abort(self, sender, payload):
        self._check_auth(sender)
        self._enter_rpc(is_control=True)
        try:
            req = decode_outcome_request(payload)
            ticket_hex = req["ticket"]
            cached, _ = self._reg.fetch_outcome(ticket_hex)
            if cached is not None:
                validated = self._reg.validate_query(sender, ticket_hex)
                return dumps_strict(validated)
            pending = self._pending
            if pending is None or pending["ticket"] != ticket_hex:
                raise ApiError("Stale")
            if sender != pending["peer"]:
                raise ApiError("Stale")
            with self._reg._lock:
                if pending["generation"] != self._reg._consumer_generation:
                    raise ApiError("Stale")
            pending["abort_requested"] = True
            try:
                self._candidate.invalidate()
            except Exception:
                pass
            self._remote.fail_gate(HandoverStale("stale handover"))
            fin = ensure_finalizer(self, pending)
            try:
                outcome = await asyncio.shield(fin)
            except asyncio.CancelledError:
                raise
            return dumps_strict(outcome)
        finally:
            self._exit_rpc()

    async def aclose(self):
        if self._shutdown.cached_error() is not None:
            raise self._shutdown.cached_error()
        existing = self._shutdown.get_task()
        if existing is not None:
            try:
                await asyncio.shield(existing)
            except asyncio.CancelledError:
                raise
            if self._shutdown.cached_error() is not None:
                raise self._shutdown.cached_error()
            return None
        self._shutdown.begin()
        self._closing = True
        try:
            loop = asyncio.get_running_loop()
        except Exception:
            loop = None
        if loop is None:
            err = ApiError("Unavailable")
            self._shutdown.mark_done(err)
            raise err
        from openrazer_daemon.misc.naga_handover_shutdown import run_shutdown
        task = loop.create_task(run_shutdown(self))
        self._shutdown.set_task(task)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        if self._shutdown.cached_error() is not None:
            raise self._shutdown.cached_error()
        return None

    async def close(self):
        return await self.aclose()
