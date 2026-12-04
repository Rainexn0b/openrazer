# SPDX-License-Identifier: GPL-2.0-or-later
"""Internal protocols, ticket, and proof types for the handover candidate.

No public RPC, no daemon imports, no filesystem, no hardware calls. These
protocols describe explicit fake-only cooperative ownership; they must never
be retrofit onto a live legacy owner.
"""

from dataclasses import dataclass
from dataclasses import field
from typing import Protocol

from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.naga_handover_transition import VerifiedSnapshot

ERR_BUSY = "handover busy"
ERR_STALE = "stale handover"
ERR_QUARANTINED = "handover quarantined"
ERR_BLOCKED = "handover blocked"


class HandoverBusy(ValueError):
    """One transition is already admitted; bounded reject-busy."""


class HandoverStale(ValueError):
    """Ticket, lease, incarnation, or generation no longer current."""


class HandoverQuarantined(ValueError):
    """Ownership retained after failure; replacement is blocked."""


class HandoverBlocked(ValueError):
    """Candidate input is validly formed but not eligible here."""


@dataclass(frozen=True, slots=True)
class HandoverTicket:
    """Fresh opaque per-request ticket; serial alone is never ownership."""

    nonce: object = field(repr=False)

    def __post_init__(self):
        if type(self.nonce) is not object:
            raise HandoverStale(ERR_STALE)


@dataclass(frozen=True, slots=True)
class CleanupAck:
    """Query-free remapping acknowledgement bound to ticket and old lease."""

    ticket: HandoverTicket = field(repr=False)
    lease: object = field(repr=False, default=None)

    def __post_init__(self):
        if not isinstance(self.ticket, HandoverTicket):
            raise HandoverStale(ERR_STALE)
        if self.lease is not None and not isinstance(self.lease, OwnershipLease):
            raise HandoverStale(ERR_STALE)


@dataclass(frozen=True, slots=True)
class ProvisionalActivation:
    """Physical effect done but not yet published; no public ownership yet."""

    ticket: HandoverTicket = field(repr=False)
    old_lease: object = field(repr=False, default=None)
    target: NagaRoute = field(repr=False, default=None)
    incarnation: object = field(repr=False, default=None)
    revision: int = 0

    def __post_init__(self):
        if not isinstance(self.ticket, HandoverTicket):
            raise HandoverStale(ERR_STALE)
        if self.old_lease is not None and not isinstance(self.old_lease, OwnershipLease):
            raise HandoverStale(ERR_STALE)
        if not isinstance(self.target, NagaRoute):
            raise HandoverStale(ERR_STALE)
        if type(self.incarnation) is not object:
            raise HandoverStale(ERR_STALE)
        if type(self.revision) is not int or not 1 <= self.revision < (1 << 64):
            raise HandoverStale(ERR_STALE)


@dataclass(frozen=True, slots=True)
class TransferProof:
    """Exact returned lease/proof; ownership-ready only, not remapping-ready."""

    lease: OwnershipLease = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.lease, OwnershipLease):
            raise HandoverStale(ERR_STALE)


class RemappingOwner(Protocol):
    """Fake-only cooperative remapping ownership; query-free fence."""

    def fence(self) -> None:
        """Synchronously stop admitting remapping/hardware work."""
        ...

    async def cleanup(self, ticket: HandoverTicket, old_lease) -> CleanupAck:
        """Release outputs, stop grabs, return an ACK bound to ticket/lease."""
        ...

    def invalidate(self) -> None:
        """Synchronous query-free invalidation; never blocks."""
        ...


class ProviderOwner(Protocol):
    """Fake-only cooperative provider ownership; never legacy close."""

    def verified_snapshot(self) -> VerifiedSnapshot:
        """Return the authoritative bookkeeping view; query-free."""
        ...

    def quarantine(self) -> None:
        """Retain the claim and block replacement; query-free, never clears."""
        ...

    def fence(self) -> None:
        ...

    async def drain(self) -> None:
        ...

    def retire_unpublish(self, old_lease) -> None:
        """Retire exactly old_lease; retain the serial claim."""
        ...

    def reverify(self, pinned: VerifiedSnapshot) -> VerifiedSnapshot:
        """Return a fresh view; fail closed if the pinned view moved."""
        ...

    async def activate_provisional(self, ticket, old_lease, target, snapshot) -> ProvisionalActivation:
        """Run the physical effect; return a provisional, not published."""
        ...

    def publish(self, provisional: ProvisionalActivation) -> OwnershipLease:
        """Commit the provisional as the exactly-one published owner."""
        ...
