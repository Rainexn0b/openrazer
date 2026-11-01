# SPDX-License-Identifier: GPL-2.0-or-later

import configparser
import grp
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openrazer_daemon.misc.local_dock_config import LocalDockOptions, STARTUP, read_configuration


class LocalDockConfigTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='local-dock-config-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config, self.intent = self.root / 'local.conf', self.root / 'intent.json'
        self.write('[Startup]\nrestore_persistence=false\n')

    def write(self, text):
        self.config.write_text(text)
        self.config.chmod(0o600)

    def options(self, **kwargs):
        values = dict(address='unix:path=/fake/local-config', config_path=str(self.config), intent_path=str(self.intent),
                      access_group=grp.getgrgid(os.getgid()).gr_name, candidate=True)
        values.update(kwargs)
        return LocalDockOptions(**values)

    def test_safe_private_configuration_supplies_only_disabled_defaults(self):
        config = read_configuration(str(self.config))
        self.assertTrue(all(not config.getboolean('Startup', name) for name in STARTUP))
        self.assertFalse(config.getboolean('General', 'verbose_logging'))
        self.assertFalse(self.intent.exists())

    def test_active_legacy_features_and_unknown_options_are_rejected(self):
        for text in ('[Startup]\nrestore_persistence=true\n', '[Startup]\nbattery_notifier=yes\n',
                     '[Startup]\nrestore_persistence=bad\n', '[Startup]\nunknown=false\n',
                     '[General]\nverbose_logging=true\n', '[Device:NAGA123]\ndriver_mode=true\n',
                     '[DEFAULT]\nrestore_persistence=false\n', '[Startup]\na=false\na=false\n'):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises((ValueError, configparser.Error)):
                    read_configuration(str(self.config))

    def test_insecure_file_or_directory_is_rejected(self):
        self.config.chmod(0o644)
        with self.assertRaises(ValueError):
            read_configuration(str(self.config))
        self.config.chmod(0o600)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            read_configuration(str(self.config))
        self.root.chmod(0o700)

    def test_symlink_multilink_fifo_and_oversize_files_are_rejected(self):
        alias = self.root / 'alias'
        alias.symlink_to(self.config)
        with self.assertRaises(OSError):
            read_configuration(str(alias))
        alias.unlink()
        os.link(self.config, alias)
        with self.assertRaises(ValueError):
            read_configuration(str(self.config))
        alias.unlink()
        os.mkfifo(alias, 0o600)
        with self.assertRaises(ValueError):
            read_configuration(str(alias))
        self.write('#' * 4097)
        with self.assertRaises(ValueError):
            read_configuration(str(self.config))

    def test_no_directories_or_configuration_are_implicitly_created(self):
        with self.assertRaises(FileNotFoundError):
            read_configuration(str(self.root / 'absent' / 'local.conf'))
        self.assertFalse((self.root / 'absent').exists())

    def test_preflight_requires_exact_opt_in_and_matching_explicit_bus(self):
        with patch.dict(os.environ, {'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/fake/local-config'}):
            self.options().preflight()
            for values in ({'candidate': False}, {'candidate': 1}, {'address': 'tcp:host=fake'},
                           {'address': 'unix:path=/different'}, {'config_path': 'relative'},
                           {'intent_path': str(self.config)}):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    self.options(**values).preflight()

    def test_root_setid_and_foreign_primary_group_are_rejected(self):
        with patch.dict(os.environ, {'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/fake/local-config'}):
            with patch('os.getuid', return_value=0), self.assertRaises(ValueError):
                self.options().preflight()
            with patch('os.geteuid', return_value=0), self.assertRaises(ValueError):
                self.options().preflight()
            with patch('os.getegid', return_value=os.getgid() + 1), self.assertRaises(ValueError):
                self.options().preflight()
            with patch('grp.getgrnam') as group:
                group.return_value.gr_gid = os.getgid() + 1
                with self.assertRaises(ValueError):
                    self.options().preflight()
