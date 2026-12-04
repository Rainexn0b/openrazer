# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
from openrazer_daemon.misc.naga_handover_ports import CleanupAck, HandoverQuarantined


class RemoteRemappingOwner:
    def __init__(self):
        self.fence_calls = 0
        self.cleanup_calls = 0
        self.invalidated = False
        self.fenced = False
        self.cleanup_entered = asyncio.Event()
        self._ack_event = asyncio.Event()
        self._ack = None
        self._fail = None
        self._ticket = None
        self._lease = None

    def reset(self):
        self.cleanup_entered = asyncio.Event()
        self._ack_event = asyncio.Event()
        self._ack = None
        self._fail = None
        self._ticket = None
        self._lease = None

    def fence(self):
        self.fence_calls += 1
        self.fenced = True

    def invalidate(self):
        self.invalidated = True

    async def cleanup(self, ticket, old_lease):
        self.cleanup_calls += 1
        self._ticket = ticket
        self._lease = old_lease
        self.cleanup_entered.set()
        await self._ack_event.wait()
        if self._fail is not None:
            raise self._fail
        if self._ack is None:
            raise HandoverQuarantined("handover quarantined")
        return self._ack

    def deliver_ack(self, ack):
        self._ack = ack
        if not self._ack_event.is_set():
            self._ack_event.set()

    def fail_gate(self, err):
        if self._fail is None:
            self._fail = err
        if not self._ack_event.is_set():
            self._ack_event.set()


class GuardedProvider:
    def __init__(self, inner, broker):
        self._inner = inner
        self._broker = broker

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def publish(self, provisional):
        reg = self._broker._reg
        with reg._lock:
            cap = None
            if reg._active_ticket is not None:
                cap = (reg._active_peer, reg._active_generation, reg._active_ticket, reg._active_incarnation, reg._active_target, reg._active_source, reg._consumer_generation, reg._incarnation_obj, reg._incarnation_hex, reg._quarantined, reg._active_target_obj, reg._active_old_lease, reg._active_incarnation_obj)
            if cap is None:
                raise HandoverQuarantined("handover quarantined")
            (peer, gen, ticket, inc_hex, target_id, source_id, cur_gen, cur_obj, cur_hex, quar, target_obj, old_lease, inc_obj) = cap
            if quar:
                raise HandoverQuarantined("handover quarantined")
            if gen != cur_gen:
                raise HandoverQuarantined("handover quarantined")
            if inc_hex != cur_hex:
                raise HandoverQuarantined("handover quarantined")
            if provisional.incarnation is not cur_obj:
                raise HandoverQuarantined("handover quarantined")
            if inc_obj is not None and provisional.incarnation is not inc_obj:
                raise HandoverQuarantined("handover quarantined")
            if target_obj is not None and provisional.target is not target_obj:
                raise HandoverQuarantined("handover quarantined")
            if old_lease is not None or provisional.old_lease is not None:
                if provisional.old_lease is not old_lease:
                    raise HandoverQuarantined("handover quarantined")
            try:
                return self._inner.publish(provisional)
            except Exception as err:
                from openrazer_daemon.misc.naga_handover_ports import HandoverStale
                if isinstance(err, HandoverStale):
                    raise HandoverQuarantined("handover quarantined") from None
                raise


async def await_first(task, event):
    entered = asyncio.get_running_loop().create_task(event.wait())
    try:
        done, _ = await asyncio.wait([task, entered], return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return "task"
        return "entered"
    finally:
        if not entered.done():
            entered.cancel()
            try:
                await entered
            except BaseException:
                pass


async def check_early_task(broker, task, ticket_hex):
    from openrazer_daemon.misc.naga_handover_api import ApiError
    from openrazer_daemon.misc.naga_handover_ports import HandoverBlocked, HandoverBusy, HandoverQuarantined, HandoverStale
    try:
        await task
    except HandoverQuarantined:
        broker._pending = None
        broker._reg.clear_active_cap()
        broker._reg.set_quarantined()
        raise ApiError("Quarantined") from None
    except HandoverStale:
        broker._pending = None
        broker._reg.clear_active_cap()
        raise ApiError("Stale") from None
    except (HandoverBlocked, HandoverBusy):
        broker._pending = None
        broker._reg.clear_active_cap()
        raise ApiError("InvalidRequest") from None
    except asyncio.CancelledError:
        raise
    except Exception:
        broker._pending = None
        broker._reg.clear_active_cap()
        raise ApiError("Unavailable") from None
    broker._pending = None
    broker._reg.clear_active_cap()
    raise ApiError("Unavailable") from None


def ensure_finalizer(broker, pending):
    if pending.get("finalizer") is not None:
        return pending["finalizer"]
    loop = asyncio.get_running_loop()
    task = loop.create_task(run_finalizer(broker, pending["ticket"]))
    pending["finalizer"] = task
    return task


async def run_finalizer(broker, ticket_hex):
    from openrazer_daemon.misc.naga_handover_ports import HandoverBlocked, HandoverBusy, HandoverQuarantined, HandoverStale
    pending = broker._pending
    if pending is None or pending.get("ticket") != ticket_hex:
        cached, _ = broker._reg.fetch_outcome(ticket_hex)
        if cached is not None:
            return cached
        return None
    try:
        proof = await pending["task"]
    except HandoverQuarantined:
        if pending.get("abort_requested"):
            outcome = broker._reg.make_outcome(ticket=ticket_hex, status="aborted", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        else:
            outcome = broker._reg.make_outcome(ticket=ticket_hex, status="quarantined", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
            broker._reg.set_quarantined()
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    except (HandoverStale, HandoverBlocked, HandoverBusy):
        if pending.get("abort_requested"):
            outcome = broker._reg.make_outcome(ticket=ticket_hex, status="aborted", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        else:
            outcome = broker._reg.make_outcome(ticket=ticket_hex, status="stale", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    except asyncio.CancelledError:
        outcome = broker._reg.make_outcome(ticket=ticket_hex, status="quarantined", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._reg.set_quarantined()
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    except Exception:
        outcome = broker._reg.make_outcome(ticket=ticket_hex, status="quarantined", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._reg.set_quarantined()
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    if pending.get("abort_requested"):
        outcome = broker._reg.make_outcome(ticket=ticket_hex, status="aborted", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    try:
        lease_hex = broker._reg.lease_id(proof.lease)
    except Exception:
        outcome = broker._reg.make_outcome(ticket=ticket_hex, status="quarantined", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=None)
        broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"]})
        broker._reg.set_quarantined()
        broker._pending = None
        broker._reg.clear_active_cap()
        return outcome
    outcome = broker._reg.make_outcome(ticket=ticket_hex, status="owned", incarnation_hex=pending["incarnation"], revision=pending["revision"], source_id=pending["source_id"], target_id=pending["target_id"], lease_id=lease_hex)
    broker._reg.cache_outcome(ticket_hex, outcome, {"peer": pending["peer"], "generation": pending["generation"], "incarnation": pending["incarnation"], "revision": pending["revision"], "source_id": pending["source_id"], "target_id": pending["target_id"], "lease_id": lease_hex})
    broker._pending = None
    broker._reg.clear_active_cap()
    return outcome
