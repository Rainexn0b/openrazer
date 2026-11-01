# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit local-only startup policy; no default paths, mkdir or legacy restore."""

import configparser
from dataclasses import dataclass
import grp
import os
from pathlib import Path
import stat

from openrazer_daemon.misc.dock_cohort import validate_path


STARTUP = ('sync_effects_enabled', 'devices_off_on_screensaver', 'restore_persistence',
           'persistence_dual_boot_quirk', 'battery_notifier')


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class LocalDockOptions:
    address: str
    config_path: str
    intent_path: str
    access_group: str
    candidate: bool = False

    def preflight(self):
        if self.candidate is not True:
            raise ValueError('Local dock daemon requires explicit boolean opt-in')
        if os.getuid() == 0 or os.geteuid() == 0 or os.getuid() != os.geteuid() or os.getgid() != os.getegid():
            raise ValueError('Local dock daemon requires an unprivileged, non-setid user')
        if (type(self.address) is not str or not self.address.startswith('unix:')
                or os.environ.get('DBUS_SESSION_BUS_ADDRESS') != self.address):
            raise ValueError('An explicit matching Unix session-bus address is required')
        for path in (self.config_path, self.intent_path):
            validate_path(path)
        if Path(self.config_path).resolve() == Path(self.intent_path).resolve():
            raise ValueError('Configuration and requested intent must be separate')
        if type(self.access_group) is not str or not self.access_group:
            raise ValueError('An explicit existing access group is required')
        group = grp.getgrnam(self.access_group)
        if group.gr_gid != os.getgid():
            raise ValueError('Launch with the existing device access group as the primary group')


def read_configuration(path):
    """Bounded owned/private regular file; reject active legacy startup policy."""
    parent = Path(path).parent
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError('Local configuration directory must be private and owned')
        directory_identity = info.st_dev, info.st_ino
        descriptor = os.open(Path(path).name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
                raise ValueError('Local configuration must be a private, owned regular file')
            with os.fdopen(descriptor, 'rb') as stream:
                descriptor = None
                payload = stream.read(4097)
                after = os.fstat(stream.fileno())
                if _stamp(after) != _stamp(info):
                    raise ValueError('Local configuration changed during read')
        finally:
            if descriptor is not None:
                os.close(descriptor)
        current = os.stat(parent, follow_symlinks=False)
        if ((current.st_dev, current.st_ino) != directory_identity or current.st_uid != os.geteuid()
                or not stat.S_ISDIR(current.st_mode) or stat.S_IMODE(current.st_mode) & 0o077
                or _stamp(os.stat(Path(path).name, dir_fd=directory, follow_symlinks=False)) != _stamp(info)):
            raise ValueError('Local configuration path changed during read')
    finally:
        os.close(directory)
    if len(payload) > 4096:
        raise ValueError('Local configuration is too large')
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(payload.decode('utf-8'))
    if config.defaults() or set(config.sections()) - {'General', 'Startup'}:
        raise ValueError('Local configuration cannot contain legacy device or default sections')
    allowed = {'General': {'verbose_logging'}, 'Startup': set(STARTUP)}
    for section in config.sections():
        if set(config[section]) - allowed[section]:
            raise ValueError('Unknown local configuration option')
        if any(config.getboolean(section, name) for name in config[section]):
            raise ValueError('Local configuration must disable legacy startup features')
    for section, names in allowed.items():
        if not config.has_section(section):
            config.add_section(section)
        for name in names:
            config.set(section, name, 'false')
    return config
