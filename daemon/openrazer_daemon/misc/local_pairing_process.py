# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit initial-pairing process factory; settings-only defaults stay unchanged."""

from openrazer_daemon.misc.local_dock_process import LocalDockProcess
from openrazer_daemon.misc.local_dock_publication import LocalDockPublication
from openrazer_daemon.misc.local_pairing_daemon import LocalPairingDaemon
from openrazer_daemon.misc.local_pairing_monitor import LocalPairingMonitor


class LocalPairingProcess(LocalDockProcess):
    def __init__(self, options, *, publication_factory=LocalDockPublication, monitor_factory=LocalPairingMonitor):
        super().__init__(options, publication_factory=publication_factory,
                         daemon_factory=lambda opts, pub, stopped: LocalPairingDaemon(opts, pub, stopped, monitor_factory=monitor_factory))
