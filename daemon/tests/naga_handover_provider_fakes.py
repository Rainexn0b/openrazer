# SPDX-License-Identifier: GPL-2.0-or-later
"""Fake provider owner with independent cooperative resource tracking.

Split from naga_handover_fakes to hold the 400-line budget; the old
module re-exports this name so all imports remain stable.
"""

import asyncio
import errno
import threading

from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_ports import HandoverTicket
from openrazer_daemon.misc.naga_handover_ports import ProvisionalActivation
from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot
from openrazer_daemon.misc.naga_handover_ports import ERR_STALE
STAGED = OSError(errno.EIO, "staged failure")


class FakeProviderOwner:
    """Emulates the provider contract; inventory is not ownership."""

    def __init__(self, ledger, *, incarnation, revision, routes=(), removals=(),
                 published=None, claim=None):
        self.ledger = ledger
        self._incarnation = incarnation
        self._revision = revision
        self._routes = tuple(routes)
        self._removals = tuple(removals)
        self._published = published
        self._claim = claim
        self._provisional = None
        self._last_retired = None
        self._quarantined = False
        self.fenced = False
        self.fence_calls = 0
        self.drain_calls = 0
        self.retire_calls = 0
        self.reverify_calls = 0
        self.provisional_calls = 0
        self.publish_calls = 0
        self.drain_gate = None
        self.provisional_gate = None
        self.drain_entered = asyncio.Event()
        self.provisional_entered = asyncio.Event()
        self.fail_fence = None
        self.fail_drain = None
        self.fail_retire = None
        self.fail_provisional = None
        self.fail_publish = None
        self.fail_snapshot = None
        self.fail_release = None
        self.fail_close_kinds = set()
        self.wrong_release = None
        self.wrong_provisional = False
        self.wrong_lease = False
        self.peer_cancel_drain = False
        self.peer_cancel_provisional = False
        self.release_calls = 0
        self.verify_calls = 0
        self.release_gate = None
        self.release_entered = asyncio.Event()
        self._res_lock = threading.Lock()
        self._resources = {}
        self._resource_version = 1
        self._last_release = None
        if published is not None:
            self._track_resource("published", lease=published)

    @property
    def published(self):
        """Return the exactly-one published lease or None."""
        return self._published

    @property
    def claim(self):
        """Return the retained serial claim."""
        return self._claim

    def verified_snapshot(self):
        """Return the authoritative bookkeeping view; query-free."""
        if self.fail_snapshot is not None:
            raise STAGED
        return VerifiedSnapshot(
            incarnation=self._incarnation,
            revision=self._revision,
            routes=self._routes,
            removals=self._removals,
            published=self._published,
            claim=self._claim,
            quarantined=self._quarantined,
        )

    def quarantine(self):
        """Retain the claim and block replacement; never clears."""
        self._quarantined = True

    def current_release_version(self):
        """Return the exact resource-mutation version; query-free."""
        return self._resource_version

    def _track_resource(self, kind, lease=None, provisional=None):
        """Track one fake owned resource independently of published variables."""
        from daemon.tests.naga_handover_resource_fakes import next_version
        rid = object()
        with self._res_lock:
            next_version(self)
            self._resources[id(rid)] = {"id": rid, "kind": kind, "epoch": self._revision,
                                        "closed": False, "lease": lease, "provisional": provisional}
        return rid

    def _find_resource(self, lease=None, provisional=None):
        """Return the open tracked record for a lease or provisional."""
        for rec in self._resources.values():
            if rec["closed"]:
                continue
            if lease is not None and rec["lease"] is lease:
                return rec
            if provisional is not None and rec["provisional"] is provisional:
                return rec
        return None

    def held_count(self):
        """Return the count of still-owned fake resources."""
        with self._res_lock:
            return sum(1 for rec in self._resources.values() if not rec["closed"])

    def inject_unknown(self):
        """Inject an unknown allocation that can never mint a clean proof."""
        from daemon.tests.naga_handover_resource_fakes import next_version
        rid = object()
        with self._res_lock:
            next_version(self)
            self._resources[id(rid)] = {"id": rid, "kind": "unknown", "epoch": self._revision,
                                        "closed": False, "lease": None, "provisional": None}
        return rid

    def clear_provisional_without_close(self):
        """Drop the provisional variable without closing; must fail shutdown."""
        self._provisional = None

    def fence(self):
        """Synchronously stop admission; query-free."""
        self.fence_calls += 1
        if self.fail_fence is not None:
            raise STAGED
        self.fenced = True

    async def drain(self):
        """Drain admitted operations outside any collection lock."""
        self.drain_calls += 1
        self.drain_entered.set()
        if self.drain_gate is not None:
            await self.drain_gate.wait()
        if self.peer_cancel_drain:
            raise asyncio.CancelledError()
        if self.fail_drain is not None:
            raise STAGED
        self.ledger.append("provider-drain")

    def retire_unpublish(self, old_lease):
        """Retire exactly old_lease; retain the serial claim."""
        from daemon.tests.naga_handover_resource_fakes import next_version
        self.retire_calls += 1
        if self.fail_retire is not None:
            raise STAGED
        if old_lease is not self._published:
            raise HandoverStale(ERR_STALE)
        with self._res_lock:
            rec = self._find_resource(lease=old_lease)
            if rec is not None:
                if rec["kind"] in self.fail_close_kinds:
                    raise STAGED
                next_version(self)
                rec["closed"] = True
        self._last_retired = old_lease
        self._published = None
        self.ledger.append("retire-unpublish")

    def reverify(self, pinned):
        """Return a fresh view; fail closed if the pinned view moved."""
        self.reverify_calls += 1
        self.ledger.append("target-reverify")
        if not isinstance(pinned, VerifiedSnapshot):
            raise HandoverStale(ERR_STALE)
        if (pinned.incarnation is not self._incarnation
                or pinned.revision != self._revision
                or pinned.routes != self._routes
                or pinned.removals != self._removals
                or pinned.claim != self._claim):
            raise HandoverStale(ERR_STALE)
        return self.verified_snapshot()

    async def activate_provisional(self, ticket, old_lease, target, snapshot):
        """Run the physical effect; return a provisional, not published."""
        from daemon.tests.naga_handover_resource_fakes import next_version
        self.provisional_calls += 1
        self.provisional_entered.set()
        if self._quarantined:
            raise HandoverStale(ERR_STALE)
        if self.provisional_gate is not None:
            await self.provisional_gate.wait()
        if not isinstance(ticket, HandoverTicket):
            raise HandoverStale(ERR_STALE)
        if old_lease is not self._last_retired and old_lease is not self._published:
            if not (old_lease is None and self._last_retired is None and self._published is None):
                raise HandoverStale(ERR_STALE)
        if target not in self._routes:
            raise HandoverStale(ERR_STALE)
        if target.incarnation is not self._incarnation:
            raise HandoverStale(ERR_STALE)
        if not isinstance(snapshot, VerifiedSnapshot):
            raise HandoverStale(ERR_STALE)
        if snapshot.incarnation is not self._incarnation or snapshot.revision != self._revision:
            raise HandoverStale(ERR_STALE)
        if self._published is not None:
            raise HandoverStale(ERR_STALE)
        if self._provisional is not None:
            raise HandoverStale(ERR_STALE)
        with self._res_lock:
            dispatch = object()
            next_version(self)
            self._resources[id(dispatch)] = {"id": dispatch, "kind": "unknown",
                                             "epoch": self._revision, "closed": False,
                                             "lease": None, "provisional": None}
        if self.peer_cancel_provisional:
            raise asyncio.CancelledError()
        if self.fail_provisional is not None:
            raise STAGED
        prov = ProvisionalActivation(
            ticket=ticket,
            old_lease=old_lease,
            target=target,
            incarnation=self._incarnation,
            revision=self._revision,
        )
        if self.wrong_provisional:
            other_ticket = HandoverTicket(nonce=object())
            prov = ProvisionalActivation(
                ticket=other_ticket,
                old_lease=old_lease,
                target=target,
                incarnation=self._incarnation,
                revision=self._revision,
            )
        with self._res_lock:
            rec = self._resources.get(id(dispatch))
            next_version(self)
            if rec is not None and rec["id"] is dispatch:
                rec["kind"] = "provisional"
                rec["provisional"] = prov
        self._provisional = prov
        self.ledger.append("single-activate")
        return prov

    def publish(self, provisional):
        """Commit the provisional as the exactly-one published owner."""
        from daemon.tests.naga_handover_resource_fakes import next_version
        self.publish_calls += 1
        if self._quarantined:
            raise HandoverStale(ERR_STALE)
        if self.fail_publish is not None:
            raise STAGED
        if provisional is not self._provisional:
            raise HandoverStale(ERR_STALE)
        if self._published is not None:
            raise HandoverStale(ERR_STALE)
        target = provisional.target
        if target not in self._routes:
            raise HandoverStale(ERR_STALE)
        if provisional.incarnation is not self._incarnation:
            raise HandoverStale(ERR_STALE)
        if provisional.revision != self._revision:
            raise HandoverStale(ERR_STALE)
        if self.wrong_lease:
            from daemon.tests.naga_handover_fakes import make_route as _mk
            other = _mk(
                target.transport,
                target.serial,
                target.generation,
                target.incarnation,
                target.usb_ancestor,
            )
            return OwnershipLease(route=other, ticket=object())
        lease = OwnershipLease(route=target, ticket=provisional.ticket.nonce)
        with self._res_lock:
            next_version(self)
            rec = self._find_resource(provisional=provisional)
            if rec is not None:
                rec["kind"] = "published"
                rec["lease"] = lease
                rec["provisional"] = None
        self._published = lease
        self._provisional = None
        self.ledger.append("publish")
        return lease

    async def release_owned_resources(self, nonce):
        """Close known owned fake resources; return an exact release proof."""
        from openrazer_daemon.misc.naga_handover_release import ResourceReleaseProof
        from daemon.tests.naga_handover_resource_fakes import forge_proof
        from daemon.tests.naga_handover_resource_fakes import next_version
        self.release_calls += 1
        self.release_entered.set()
        if self.fail_release is not None:
            raise STAGED
        if type(nonce) is not object:
            raise HandoverStale(ERR_STALE)
        if self.release_gate is not None:
            await self.release_gate.wait()
        if self.wrong_release is not None:
            return forge_proof(self, nonce, self.wrong_release)
        with self._res_lock:
            owned = [rec for rec in self._resources.values() if not rec["closed"]]
            for rec in owned:
                if rec["kind"] in ("unknown", "inflight"):
                    raise HandoverStale(ERR_STALE) from None
                if rec["kind"] == "published" and rec["lease"] is not self._published:
                    raise HandoverStale(ERR_STALE) from None
                if rec["kind"] == "provisional" and rec["provisional"] is not self._provisional:
                    raise HandoverStale(ERR_STALE) from None
            first_err = None
            closed_ids = []
            for rec in owned:
                if rec["kind"] in self.fail_close_kinds:
                    if first_err is None:
                        first_err = STAGED
                    continue
                next_version(self)
                rec["closed"] = True
                closed_ids.append(rec["id"])
                self.ledger.append("resource-close")
            if first_err is not None:
                raise first_err
        self._provisional = None
        with self._res_lock:
            version = self._resource_version
            self._last_release = {"nonce": nonce, "version": version,
                                  "closed": frozenset(closed_ids)}
        return ResourceReleaseProof(issuer=self, incarnation=self._incarnation, nonce=nonce,
                                    generation=version, closed=tuple(closed_ids), remaining=0)

    def verify_release(self, proof):
        """Fresh final check; synchronous exact-None success only."""
        from openrazer_daemon.misc.naga_handover_release import ResourceReleaseProof
        from daemon.tests.naga_handover_resource_fakes import validate_closed_set
        self.verify_calls += 1
        if type(proof) is not ResourceReleaseProof:
            raise HandoverStale(ERR_STALE) from None
        if proof.issuer is not self:
            raise HandoverStale(ERR_STALE) from None
        if proof.incarnation is not self._incarnation:
            raise HandoverStale(ERR_STALE) from None
        if type(proof.generation) is not int or proof.generation != self._resource_version:
            raise HandoverStale(ERR_STALE) from None
        if type(proof.remaining) is not int or proof.remaining != 0:
            raise HandoverStale(ERR_STALE) from None
        with self._res_lock:
            stored = self._last_release
            if stored is None:
                raise HandoverStale(ERR_STALE) from None
            if stored["nonce"] is not proof.nonce:
                raise HandoverStale(ERR_STALE) from None
            if stored["version"] != proof.generation:
                raise HandoverStale(ERR_STALE) from None
            validate_closed_set(self, proof.closed, stored["closed"])
            for rec in self._resources.values():
                if not rec["closed"]:
                    raise HandoverStale(ERR_STALE) from None
        if self._published is not None or self._provisional is not None:
            raise HandoverStale(ERR_STALE) from None
        return None
