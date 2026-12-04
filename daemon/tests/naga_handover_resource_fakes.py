# SPDX-License-Identifier: GPL-2.0-or-later
"""Producer-private proof helpers for the fake resource tracker.

Split from the provider fakes to hold the 400-line budget. Forged
proofs and closed-set validation live here; the provider delegates.
No public wire, no hardware, no generic framework.
"""

from openrazer_daemon.misc.naga_handover_ports import ERR_STALE
from openrazer_daemon.misc.naga_handover_ports import HandoverStale
from openrazer_daemon.misc.naga_handover_release import ResourceReleaseProof

_TOP = (1 << 64) - 1


def next_version(provider):
    """Bump the ownership-mutation counter; fail closed at exhaustion.

    The fence can never reuse MAX: at exhaustion raise before any
    further mutation so no proof ever certifies a reused version.
    """
    if provider._resource_version >= _TOP:
        raise HandoverStale(ERR_STALE) from None
    provider._resource_version += 1
    return provider._resource_version


def validate_closed_set(provider, closed, expected):
    """Require the exact closed set of this attempt.

    No duplicates, no untracked/foreign/open identities, and no
    omission or extra prior-attempt identities: the set must equal
    exactly the IDs closed by this release attempt.
    """
    if type(closed) is not tuple:
        raise HandoverStale(ERR_STALE) from None
    seen = set()
    for rid in closed:
        if type(rid) is not object:
            raise HandoverStale(ERR_STALE) from None
        key = id(rid)
        if key in seen:
            raise HandoverStale(ERR_STALE) from None
        seen.add(key)
        rec = provider._resources.get(key)
        if rec is None or rec["id"] is not rid:
            raise HandoverStale(ERR_STALE) from None
        if not rec["closed"]:
            raise HandoverStale(ERR_STALE) from None
    if seen != set(id(rid) for rid in expected):
        raise HandoverStale(ERR_STALE) from None


def forge_proof(provider, nonce, mode):
    """Mint a stale or forged proof without closing; held is preserved."""
    ver = provider._resource_version
    if mode == "type":
        return True
    if mode == "issuer":
        return ResourceReleaseProof(issuer=object(), incarnation=provider._incarnation,
                                    nonce=nonce, generation=ver, closed=(), remaining=0)
    if mode == "incarnation":
        return ResourceReleaseProof(issuer=provider, incarnation=object(),
                                    nonce=nonce, generation=ver, closed=(), remaining=0)
    if mode == "nonce":
        return ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                    nonce=object(), generation=ver, closed=(), remaining=0)
    if mode == "stale":
        old = ver - 1 if ver > 1 else ver + 1
        return ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                    nonce=nonce, generation=old, closed=(), remaining=0)
    if mode == "bool":
        proof = object.__new__(ResourceReleaseProof)
        object.__setattr__(proof, "issuer", provider)
        object.__setattr__(proof, "incarnation", provider._incarnation)
        object.__setattr__(proof, "nonce", nonce)
        object.__setattr__(proof, "generation", True)
        object.__setattr__(proof, "closed", ())
        object.__setattr__(proof, "remaining", 0)
        return proof
    if mode == "after":
        proof = ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                     nonce=nonce, generation=ver, closed=(), remaining=0)
        provider.inject_unknown()
        return proof
    if mode == "after_close":
        proof = ResourceReleaseProof(issuer=provider, incarnation=provider._incarnation,
                                     nonce=nonce, generation=ver, closed=(), remaining=0)
        rid = provider.inject_unknown()
        rec = provider._resources.get(id(rid))
        if rec is not None:
            rec["closed"] = True
        next_version(provider)
        return proof
    raise HandoverStale(ERR_STALE) from None
