# SPDX-License-Identifier: GPL-2.0-or-later
"""Pure verified-record types for the simulated wired-preemption candidate.

Fake-only simulation. Production dual attachment remains a conflict; this
candidate is never imported or activated by the daemon.

String checks here are NOT physical provenance. A future adapter must mint
verified USB records from live ancestors and revalidate around actual I/O.
No filesystem inspection happens in this module.
"""

from dataclasses import dataclass
from dataclasses import field
from pathlib import PurePosixPath

from openrazer_daemon.misc.serial_identity import is_trustworthy_naga_serial

NAGA_VID = 0x1532
WIRED_PID = 0x00E7
WIRELESS_PID = 0x00E8

TRANSPORT_WIRED = "wired"
TRANSPORT_HYPER = "hyperspeed"
TRANSPORT_DOCK = "mouse_dock_pro"

PRIORITY = (TRANSPORT_WIRED, TRANSPORT_DOCK, TRANSPORT_HYPER)
SUPPORTED_TRANSPORTS = frozenset({TRANSPORT_WIRED, TRANSPORT_HYPER})

_MAX_GENERATION = (1 << 64) - 1
_MAX_ANCESTOR_LEN = 256

ERR_UNSUPPORTED = "unsupported transport"
ERR_IDENTITY = "invalid route identity"
ERR_SERIAL = "untrustworthy serial"
ERR_GENERATION = "invalid generation"
ERR_INCARNATION = "invalid incarnation"
ERR_CONNECTION = "invalid connection"
ERR_TOPOLOGY = "invalid topology"


class HandoverRejected(ValueError):
    """Fixed-message rejection; never carries serials, paths, or causes."""


def _is_native_int(value):
    return type(value) is int


def _valid_ancestor(value):
    if not isinstance(value, str):
        return False
    if len(value) < 13 or len(value) > _MAX_ANCESTOR_LEN:
        return False
    if "\x00" in value or "\n" in value or " " in value or "\t" in value:
        return False
    if "//" in value or value.endswith("/"):
        return False
    if "/./" in value or "/../" in value:
        return False
    try:
        parsed = PurePosixPath(value)
    except Exception:
        return False
    if not parsed.is_absolute():
        return False
    parts = parsed.parts
    if len(parts) < 4:
        return False
    if parts[1] != "sys" or parts[2] != "devices":
        return False
    for part in parts:
        if part in (".", ".."):
            return False
    lowered = [part.lower() for part in parts]
    for part in lowered:
        if part == "virtual" or part.startswith("virtual"):
            return False
        if part.startswith("input") or "event" in part:
            return False
        if part in ("by-id", "by-path"):
            return False
    if not any(part.startswith("usb") for part in lowered):
        return False
    final = lowered[-1]
    if "virtual" in final or "input" in final or "event" in final:
        return False
    if "-" not in final:
        return False
    return True


def _valid_incarnation(token):
    return type(token) is object


def priority_index(transport):
    """Return the global priority rank; lower wins."""
    try:
        return PRIORITY.index(transport)
    except ValueError:
        raise HandoverRejected(ERR_UNSUPPORTED) from None


def highest_priority(routes):
    """Return the highest-priority route among verified routes."""
    items = list(routes)
    if not items:
        raise HandoverRejected(ERR_TOPOLOGY)
    for item in items:
        if not isinstance(item, NagaRoute):
            raise HandoverRejected(ERR_IDENTITY)
    best = items[0]
    for item in items[1:]:
        if priority_index(item.transport) < priority_index(best.transport):
            best = item
    return best


@dataclass(frozen=True, slots=True)
class NagaRoute:
    """One verified physical USB route for a single shared mouse."""

    transport: str
    vid: int
    pid: int
    serial: str = field(repr=False)
    generation: int = 0
    incarnation: object = field(repr=False, default=None)
    usb_ancestor: str = field(repr=False, default="")

    def __post_init__(self):
        if type(self.transport) is not str:
            raise HandoverRejected(ERR_UNSUPPORTED)
        if self.transport not in SUPPORTED_TRANSPORTS:
            raise HandoverRejected(ERR_UNSUPPORTED)
        if not _is_native_int(self.vid) or self.vid != NAGA_VID:
            raise HandoverRejected(ERR_IDENTITY)
        want = WIRED_PID if self.transport == TRANSPORT_WIRED else WIRELESS_PID
        if not _is_native_int(self.pid) or self.pid != want:
            raise HandoverRejected(ERR_IDENTITY)
        if type(self.serial) is not str or not is_trustworthy_naga_serial(self.serial):
            raise HandoverRejected(ERR_SERIAL)
        if not _is_native_int(self.generation):
            raise HandoverRejected(ERR_GENERATION)
        if not 1 <= self.generation <= _MAX_GENERATION:
            raise HandoverRejected(ERR_GENERATION)
        if not _valid_incarnation(self.incarnation):
            raise HandoverRejected(ERR_INCARNATION)
        if not _valid_ancestor(self.usb_ancestor):
            raise HandoverRejected(ERR_CONNECTION)


@dataclass(frozen=True, slots=True)
class OwnershipLease:
    """Pinned ownership record; serial alone is never ownership."""

    route: NagaRoute = field(repr=False)
    ticket: object = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.route, NagaRoute):
            raise HandoverRejected(ERR_IDENTITY)
        if type(self.ticket) is not object:
            raise HandoverRejected(ERR_GENERATION)


def same_mouse(first, second):
    """Return True when two verified routes share one mouse serial."""
    if not isinstance(first, NagaRoute) or not isinstance(second, NagaRoute):
        raise HandoverRejected(ERR_IDENTITY)
    return first.serial == second.serial


def validate_topology(routes):
    """Fail closed on distinct serials or duplicate routes per transport."""
    items = list(routes)
    if len(items) == 0 or len(items) > 2:
        raise HandoverRejected(ERR_TOPOLOGY)
    for item in items:
        if not isinstance(item, NagaRoute):
            raise HandoverRejected(ERR_IDENTITY)
    if len({item.serial for item in items}) != 1:
        raise HandoverRejected(ERR_TOPOLOGY)
    transports = [item.transport for item in items]
    if len(set(transports)) != len(transports):
        raise HandoverRejected(ERR_TOPOLOGY)
    anchors = [item.usb_ancestor for item in items]
    if len(set(anchors)) != len(anchors):
        raise HandoverRejected(ERR_TOPOLOGY)
    return items[0].serial
