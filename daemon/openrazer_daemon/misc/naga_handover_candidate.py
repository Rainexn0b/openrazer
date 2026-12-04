# SPDX-License-Identifier: GPL-2.0-or-later
"""Owned async coordinator for the simulated wired-preemption candidate.

Fake-only. Never imported by the daemon. Production dual attachment stays
a conflict. Ownership-ready only; invalidation during dispatched physical
work cannot recall I/O; it fences, retains the claim, and suppresses new
publication. Sync invalidate only fences; the future adapter must always
await close to release held state.
"""

import asyncio

from openrazer_daemon.misc.naga_handover_identity import HandoverRejected
from openrazer_daemon.misc.naga_handover_identity import highest_priority
from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_ports import CleanupAck
from openrazer_daemon.misc.naga_handover_ports import HandoverBlocked
from openrazer_daemon.misc.naga_handover_ports import HandoverBusy
from openrazer_daemon.misc.naga_handover_ports import HandoverQuarantined
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_ports import HandoverTicket
from openrazer_daemon.misc.naga_handover_ports import ProvisionalActivation
from openrazer_daemon.misc.naga_handover_ports import TransferProof
from openrazer_daemon.misc.naga_handover_ports import ERR_BLOCKED
from openrazer_daemon.misc.naga_handover_ports import ERR_BUSY
from openrazer_daemon.misc.naga_handover_ports import ERR_QUARANTINED
from openrazer_daemon.misc.naga_handover_ports import ERR_STALE
from openrazer_daemon.misc.naga_handover_task import HandoverOperation
from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot


def _fresh_ticket():
    return HandoverTicket(nonce=object())


def _quarantine_error():
    return HandoverQuarantined(ERR_QUARANTINED)


class NagaHandoverCandidate:
    """One pending operation at a time; waiters join via shield only."""

    def __init__(self, *, current, remapping, provider):
        if current is not None and not isinstance(current, OwnershipLease):
            raise HandoverRejected("handover rejected")
        if remapping is None or provider is None:
            raise HandoverRejected("handover rejected")
        self._current = current
        self._remapping = remapping
        self._provider = provider
        self._invalidated = False
        self._quarantined = False
        self._cached = None
        self._loop = None
        self._op = None

    @property
    def current_lease(self):
        """Return the pinned current lease, if any."""
        return self._current

    @property
    def quarantined(self):
        """Return True after a terminal barrier."""
        return self._quarantined

    def _check_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise HandoverStale(ERR_STALE) from None

    def _pending(self):
        op = self._op
        return op is not None and op.is_pending()

    def _hold_quarantine(self):
        self._quarantined = True
        if self._cached is None:
            self._cached = _quarantine_error()
        try:
            self._provider.quarantine()
        except Exception:
            pass

    def _cache_quarantine(self, op, err):
        """Cache one canonical quarantine error for op and controller."""
        self._quarantined = True
        try:
            self._provider.quarantine()
        except Exception:
            pass
        if self._cached is None:
            self._cached = err
        if op.error is None:
            op.set_error(self._cached)

    def _cache_stale(self, op, err):
        """Cache pre-retirement stale on the owned op only."""
        if op.error is None:
            op.set_error(err)

    def fence(self):
        """Attempt both fences; quarantine and report on any failure."""
        failed = False
        try:
            self._remapping.fence()
        except Exception:
            failed = True
        try:
            self._provider.fence()
        except Exception:
            failed = True
        if failed:
            self._hold_quarantine()
            raise self._cached from None

    def invalidate(self):
        """Fence-only; mandatory await close releases held state."""
        if self._invalidated:
            return
        self._invalidated = True
        op = self._op
        if op is not None and op.is_pending():
            op.mark_stale()
        try:
            self._remapping.fence()
        except Exception:
            self._hold_quarantine()
        try:
            self._provider.fence()
        except Exception:
            self._hold_quarantine()
        try:
            self._remapping.invalidate()
        except Exception:
            self._hold_quarantine()

    async def join(self):
        """Join the owned task; never cancels it; replays cached failure."""
        self._check_loop()
        op = self._op
        if op is None:
            if self._cached is not None:
                raise self._cached
            return None
        try:
            return await op.join()
        except asyncio.CancelledError:
            raise

    async def aclose(self):
        """Clean release without activation; exact once per current owner."""
        self._check_loop()
        self.invalidate()
        if self._cached is not None and (self._op is None or not self._op.is_pending()):
            raise self._cached
        op = self._op
        if op is not None and op.is_pending():
            return await op.join()
        if self._current is None and op is not None and not op.is_pending():
            if op.error is not None:
                raise op.error
            return None
        ticket = _fresh_ticket()
        close_op = HandoverOperation(ticket=ticket, old_lease=self._current,
                                     target=None, pinned=None)
        self._op = close_op
        loop = asyncio.get_running_loop()
        close_op.set_task(loop.create_task(self._run_close(close_op)))
        try:
            return await close_op.join()
        except asyncio.CancelledError:
            close_op.mark_stale()
            raise

    async def _run_close(self, op):
        try:
            remap_ok = True
            prov_ok = True
            try:
                self._remapping.fence()
            except Exception:
                remap_ok = False
            try:
                self._provider.fence()
            except Exception:
                prov_ok = False
            try:
                ack = await self._remapping.cleanup(op.ticket, op.old_lease)
            except asyncio.CancelledError:
                raise _quarantine_error() from None
            except Exception:
                raise _quarantine_error() from None
            if not isinstance(ack, CleanupAck):
                raise _quarantine_error() from None
            if ack.ticket is not op.ticket or ack.lease is not op.old_lease:
                raise _quarantine_error() from None
            if not (remap_ok and prov_ok):
                raise _quarantine_error() from None
            try:
                await self._provider.drain()
            except asyncio.CancelledError:
                raise _quarantine_error() from None
            except Exception:
                raise _quarantine_error() from None
            try:
                self._provider.retire_unpublish(op.old_lease)
            except Exception:
                raise _quarantine_error() from None
            self._current = None
            op.set_result(None)
            return None
        except HandoverQuarantined as err:
            self._cache_quarantine(op, err)
            return None
        except HandoverStale:
            self._cache_quarantine(op, _quarantine_error())
            return None
        except asyncio.CancelledError:
            self._cache_quarantine(op, _quarantine_error())
            return None
        except Exception:
            self._cache_quarantine(op, _quarantine_error())
            return None

    async def request_handover(self, target):
        """Select the highest eligible verified route; run one transition."""
        self._check_loop()
        if self._invalidated:
            raise HandoverStale(ERR_STALE) from None
        if self._quarantined:
            if self._cached is not None:
                raise self._cached
            raise HandoverQuarantined(ERR_QUARANTINED) from None
        if self._pending():
            raise HandoverBusy(ERR_BUSY) from None
        if self._cached is not None:
            raise self._cached from None
        try:
            snap = self._provider.verified_snapshot()
        except Exception:
            raise HandoverBlocked(ERR_BLOCKED) from None
        if not isinstance(snap, VerifiedSnapshot):
            raise HandoverBlocked(ERR_BLOCKED) from None
        if snap.quarantined:
            self._hold_quarantine()
            raise self._cached from None
        if snap.published is not self._current:
            raise HandoverStale(ERR_STALE) from None
        if not isinstance(target, NagaRoute):
            raise HandoverBlocked(ERR_BLOCKED) from None
        if not any(target == item for item in snap.routes):
            raise HandoverBlocked(ERR_BLOCKED) from None
        if target.incarnation is not snap.incarnation:
            raise HandoverStale(ERR_STALE) from None
        try:
            best = highest_priority(snap.routes)
        except HandoverRejected:
            raise HandoverBlocked(ERR_BLOCKED) from None
        if target != best:
            raise HandoverBlocked(ERR_BLOCKED) from None
        if self._current is not None:
            cur = self._current.route
            in_routes = any(cur == item for item in snap.routes)
            in_removed = any(cur == item for item in snap.removals)
            if not in_routes and not in_removed:
                raise HandoverBlocked(ERR_BLOCKED) from None
            if target == cur:
                return TransferProof(lease=self._current)
        op = HandoverOperation(ticket=_fresh_ticket(), old_lease=self._current,
                               target=target, pinned=snap)
        self._op = op
        loop = asyncio.get_running_loop()
        op.set_task(loop.create_task(self._run(op)))
        try:
            return await op.join()
        except asyncio.CancelledError:
            op.mark_stale()
            try:
                self._remapping.fence()
            except Exception:
                self._hold_quarantine()
            try:
                self._provider.fence()
            except Exception:
                self._hold_quarantine()
            raise

    async def _run(self, op):
        retired = False
        try:
            fence_ok = True
            try:
                self._remapping.fence()
            except Exception:
                fence_ok = False
            try:
                self._provider.fence()
            except Exception:
                fence_ok = False
            try:
                ack = await self._remapping.cleanup(op.ticket, op.old_lease)
            except asyncio.CancelledError:
                raise _quarantine_error() from None
            except Exception:
                raise _quarantine_error() from None
            if self._invalidated or op.stale:
                raise HandoverStale(ERR_STALE) from None
            if not isinstance(ack, CleanupAck):
                raise _quarantine_error() from None
            if ack.ticket is not op.ticket or ack.lease is not op.old_lease:
                raise _quarantine_error() from None
            if not fence_ok:
                raise _quarantine_error() from None
            try:
                await self._provider.drain()
            except asyncio.CancelledError:
                raise _quarantine_error() from None
            except Exception:
                raise _quarantine_error() from None
            if self._invalidated or op.stale:
                raise HandoverStale(ERR_STALE) from None
            try:
                self._provider.retire_unpublish(op.old_lease)
            except Exception:
                raise _quarantine_error() from None
            retired = True
            try:
                fresh = self._provider.reverify(op.pinned)
            except Exception:
                raise _quarantine_error() from None
            if not isinstance(fresh, VerifiedSnapshot):
                raise _quarantine_error() from None
            if fresh.quarantined:
                raise _quarantine_error() from None
            if (fresh.incarnation is not op.pinned.incarnation
                    or fresh.revision != op.pinned.revision
                    or fresh.routes != op.pinned.routes
                    or fresh.removals != op.pinned.removals
                    or fresh.published is not None
                    or fresh.claim != op.pinned.claim):
                raise _quarantine_error() from None
            if self._invalidated or op.stale:
                raise _quarantine_error() from None
            try:
                prov = await self._provider.activate_provisional(
                    op.ticket, op.old_lease, op.target, fresh)
            except asyncio.CancelledError:
                raise _quarantine_error() from None
            except Exception:
                raise _quarantine_error() from None
            if not isinstance(prov, ProvisionalActivation):
                raise _quarantine_error() from None
            if (prov.ticket is not op.ticket or prov.old_lease is not op.old_lease
                    or prov.target != op.target
                    or prov.incarnation is not fresh.incarnation
                    or prov.revision != fresh.revision):
                raise _quarantine_error() from None
            if self._invalidated or op.stale:
                try:
                    self._provider.fence()
                except Exception:
                    pass
                raise _quarantine_error() from None
            try:
                lease = self._provider.publish(prov)
            except Exception:
                raise _quarantine_error() from None
            if not isinstance(lease, OwnershipLease):
                raise _quarantine_error() from None
            if lease.route != op.target or lease.ticket is not op.ticket.nonce:
                raise _quarantine_error() from None
            self._current = lease
            op.set_result(TransferProof(lease=lease))
            return op.result
        except HandoverQuarantined as err:
            self._cache_quarantine(op, err)
            return None
        except HandoverStale as err:
            if retired:
                self._cache_quarantine(op, _quarantine_error())
                return None
            self._cache_stale(op, err)
            return None
        except asyncio.CancelledError:
            self._cache_quarantine(op, _quarantine_error())
            return None
        except Exception:
            self._cache_quarantine(op, _quarantine_error())
            return None
