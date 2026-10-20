# SPDX-License-Identifier: GPL-2.0-or-later

"""Internal route records; deliberately independent of hardware model profiles.

These are not the public transport API. A generation identifies one registration
in one collection; callers must retain the exact record, not reconstruct it from
saved values or treat a generation as authorization across daemon restarts.
"""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class DeviceRoute:
    device_id: str
    physical_id: str
    parent_serial: Optional[str] = None
    slot: int = 0

    def __post_init__(self):
        if not isinstance(self.device_id, str) or not self.device_id or not isinstance(self.physical_id, str) or not self.physical_id:
            raise ValueError('A route needs logical and physical identifiers')
        if type(self.slot) is not int:
            raise ValueError('A route slot must be an integer, not a flag or text')
        if self.parent_serial is None:
            if self.slot != 0 or self.device_id != self.physical_id:
                raise ValueError('A direct route must refer to its own physical device')
        elif not isinstance(self.parent_serial, str) or not self.parent_serial or self.device_id == self.physical_id or not 1 <= self.slot <= 255:
            raise ValueError('A child route needs a parent, distinct logical ID, and slot')


@dataclass(frozen=True)
class DeviceIdentity:
    route: DeviceRoute
    serial: str
    generation: int
