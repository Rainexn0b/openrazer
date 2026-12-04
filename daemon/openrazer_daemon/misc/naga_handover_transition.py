# SPDX-License-Identifier: GPL-2.0-or-later
"""Verified snapshot for the simulated wired-preemption candidate.

Fake-only. A snapshot is the provider bookkeeping view pinned at admission
and rechecked after retirement and before publication. Per-route generation
is independent of the topology revision: new cable appearance advances the
revision while an old lease stays valid until retirement.
"""

from dataclasses import dataclass
from dataclasses import field

from openrazer_daemon.misc.naga_handover_identity import HandoverRejected
from openrazer_daemon.misc.naga_handover_identity import NagaRoute
from openrazer_daemon.misc.naga_handover_identity import OwnershipLease
from openrazer_daemon.misc.serial_identity import is_trustworthy_naga_serial

ERR_SNAPSHOT = "invalid snapshot"
_MAX_REVISION = (1 << 64) - 1


def _native_int(value):
    return type(value) is int


@dataclass(frozen=True, slots=True)
class VerifiedSnapshot:
    """Authoritative bookkeeping view; never fabricated by the coordinator."""

    incarnation: object = field(repr=False)
    revision: int = 0
    routes: tuple = field(repr=False, default=())
    removals: tuple = field(repr=False, default=())
    published: object = field(repr=False, default=None)
    claim: object = field(repr=False, default=None)
    quarantined: bool = False

    def __post_init__(self):
        if type(self.incarnation) is not object:
            raise HandoverRejected(ERR_SNAPSHOT)
        if type(self.quarantined) is not bool:
            raise HandoverRejected(ERR_SNAPSHOT)
        if not _native_int(self.revision):
            raise HandoverRejected(ERR_SNAPSHOT)
        if not 1 <= self.revision <= _MAX_REVISION:
            raise HandoverRejected(ERR_SNAPSHOT)
        if type(self.routes) is not tuple or type(self.removals) is not tuple:
            raise HandoverRejected(ERR_SNAPSHOT)
        if len(self.routes) > 2 or len(self.removals) > 2:
            raise HandoverRejected(ERR_SNAPSHOT)
        for item in self.routes + self.removals:
            if not isinstance(item, NagaRoute):
                raise HandoverRejected(ERR_SNAPSHOT)
            if item.incarnation is not self.incarnation:
                raise HandoverRejected(ERR_SNAPSHOT)
        serials = {item.serial for item in self.routes + self.removals}
        if len(serials) > 1:
            raise HandoverRejected(ERR_SNAPSHOT)
        if self.routes:
            transports = [item.transport for item in self.routes]
            if len(set(transports)) != len(transports):
                raise HandoverRejected(ERR_SNAPSHOT)
            anchors = [item.usb_ancestor for item in self.routes]
            if len(set(anchors)) != len(anchors):
                raise HandoverRejected(ERR_SNAPSHOT)
        if self.removals:
            transports = [item.transport for item in self.removals]
            if len(set(transports)) != len(transports):
                raise HandoverRejected(ERR_SNAPSHOT)
            anchors = [item.usb_ancestor for item in self.removals]
            if len(set(anchors)) != len(anchors):
                raise HandoverRejected(ERR_SNAPSHOT)
        if self.published is not None and not isinstance(self.published, OwnershipLease):
            raise HandoverRejected(ERR_SNAPSHOT)
        if self.claim is not None:
            if type(self.claim) is not str or not is_trustworthy_naga_serial(self.claim):
                raise HandoverRejected(ERR_SNAPSHOT)
        if self.published is not None:
            if self.published.route.incarnation is not self.incarnation:
                raise HandoverRejected(ERR_SNAPSHOT)
            if self.claim is None or self.published.route.serial != self.claim:
                raise HandoverRejected(ERR_SNAPSHOT)
        if self.claim is not None and serials and self.claim not in serials:
            raise HandoverRejected(ERR_SNAPSHOT)
        if self.claim is None and (self.routes or self.removals or self.published is not None):
            raise HandoverRejected(ERR_SNAPSHOT)
        for route in self.routes:
            if any(route == removed for removed in self.removals):
                raise HandoverRejected(ERR_SNAPSHOT)
