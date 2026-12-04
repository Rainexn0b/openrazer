# SPDX-License-Identifier: GPL-2.0-or-later

"""Pairing-only source embedding policy. No default paths or intent storage."""

from dataclasses import dataclass
import grp
import os

from openrazer_daemon.misc.dock_cohort import validate_path


@dataclass(frozen=True)
class LocalPairingOptions:
    address: str
    config_path: str
    access_group: str
    candidate: bool = False
    pairing: bool = False

    def preflight(self):
        if self.candidate is not True or self.pairing is not True:
            raise ValueError('Local initial pairing requires both explicit boolean opt-ins')
        if os.getuid() == 0 or os.geteuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid():
            raise ValueError('Local pairing requires an unprivileged, non-setid user')
        if (type(self.address) is not str or not self.address.startswith('unix:')
                or os.environ.get('DBUS_SESSION_BUS_ADDRESS') != self.address):
            raise ValueError('An explicit matching Unix session-bus address is required')
        validate_path(self.config_path)
        if type(self.access_group) is not str or not self.access_group or grp.getgrnam(self.access_group).gr_gid != os.getgid():
            raise ValueError('Use the existing device access group as the primary group')
