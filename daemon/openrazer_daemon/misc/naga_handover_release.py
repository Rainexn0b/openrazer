# SPDX-License-Identifier: GPL-2.0-or-later
"""Producer-private cooperative resource-release proof for shutdown.

Shutdown-only extension. No public wire, bus, JSON keys, statuses, or
remapping_ready change. No domain/ports change. Not a generic framework.
Fake-provider only; never retrofit onto a live legacy owner.

Resource version (generation) is the fake ownership-mutation counter,
distinct from the topology revision: it increments on every resource
allocation, ownership transfer, and closure. A cleanup proof carries
the FINAL post-close version; shutdown compares it against a freshly
read final version with strict native-int equality. Topology revision
is pinned separately and never compared against the proof version.
"""

from dataclasses import dataclass
from dataclasses import field
from typing import Protocol

from openrazer_daemon.misc.naga_handover_ports import ERR_STALE
from openrazer_daemon.misc.naga_handover_ports import HandoverStale

_MAX_VERSION = (1 << 64) - 1


def mint_release_nonce():
    """Return a fresh opaque per-shutdown-attempt nonce."""
    return object()


def is_native_version(value):
    """Return True for an exact native-int version in range (never bool)."""
    return type(value) is int and 1 <= value <= _MAX_VERSION


@dataclass(frozen=True, slots=True)
class ResourceReleaseProof:
    """Strict immutable proof that zero owned resources remain.

    generation is the FINAL post-close resource version, not the
    topology revision. closed is the exact set of resource identities
    closed by this release: no duplicates, no untracked or foreign
    identities, every entry an opaque object.
    """

    issuer: object = field(repr=False)
    incarnation: object = field(repr=False)
    nonce: object = field(repr=False)
    generation: int = 0
    closed: tuple = field(repr=False, default=())
    remaining: int = 0

    def __post_init__(self):
        if self.issuer is None:
            raise HandoverStale(ERR_STALE) from None
        if type(self.incarnation) is not object:
            raise HandoverStale(ERR_STALE) from None
        if type(self.nonce) is not object:
            raise HandoverStale(ERR_STALE) from None
        if not is_native_version(self.generation):
            raise HandoverStale(ERR_STALE) from None
        if type(self.closed) is not tuple:
            raise HandoverStale(ERR_STALE) from None
        for rid in self.closed:
            if type(rid) is not object:
                raise HandoverStale(ERR_STALE) from None
        if type(self.remaining) is not int or self.remaining < 0:
            raise HandoverStale(ERR_STALE) from None


class ShutdownResourceOwner(Protocol):
    """Cooperative shutdown-only resource ownership; query-free close.

    verify_release MUST be synchronous and return exactly None on
    success (never await it). Any other documented native result --
    False, True, non-None, malformed, raised -- is not a clean proof.
    current_release_version MUST return the exact native-int mutation
    counter with no side effects.
    """

    def fence(self) -> None:
        """Synchronously stop admission; query-free."""
        ...

    async def drain(self) -> None:
        """Drain admitted operations outside any collection lock."""
        ...

    def current_release_version(self) -> int:
        """Return the exact resource-mutation version; query-free."""
        ...

    async def release_owned_resources(self, nonce: object):
        """Close known owned resources; return an exact proof."""
        ...

    def verify_release(self, proof: ResourceReleaseProof) -> None:
        """Fresh final bookkeeping check; return exactly None or fail."""
        ...


def check_release_proof(proof, *, issuer, incarnation, nonce, generation):
    """Return True only for an exact proof bound to this shutdown attempt.

    generation is the freshly read FINAL resource version. Topology
    revision is never compared here; the caller pins it separately.
    """
    if type(proof) is not ResourceReleaseProof:
        return False
    if proof.issuer is not issuer:
        return False
    if proof.incarnation is not incarnation:
        return False
    if proof.nonce is not nonce:
        return False
    if not is_native_version(proof.generation) or not is_native_version(generation):
        return False
    if proof.generation != generation:
        return False
    if type(proof.closed) is not tuple:
        return False
    for rid in proof.closed:
        if type(rid) is not object:
            return False
    if type(proof.remaining) is not int:
        return False
    if proof.remaining != 0:
        return False
    return True
