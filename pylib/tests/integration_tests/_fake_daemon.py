# SPDX-License-Identifier: GPL-2.0-or-later

"""Owned fake-daemon lifecycle; no host udev, desktop, or service activation."""

import multiprocessing
import os
from pathlib import Path
import signal
import tempfile
import traceback
import unittest
from unittest.mock import Mock

import dbus

from openrazer._fake_driver import FakeDevice
from openrazer_daemon.daemon import RazerDaemon


class IsolatedDaemon(RazerDaemon):
    def _check_plugdev_group(self):
        return True

    def _init_udev_monitor(self):
        self._udev_observer = Mock()
        self._udev_context = Mock()
        self._udev_context.list_devices.side_effect = AssertionError('Host udev access forbidden')

    def _init_screensaver_monitor(self):
        self._screensaver_monitor = Mock(monitoring=False)

    def _init_autosave_persistence(self):
        pass


def run_fake_daemon(driver_dir, log_dir, ready):
    try:
        daemon = IsolatedDaemon(test_dir=driver_dir, log_dir=log_dir)
    except Exception:
        ready.send(traceback.format_exc())
        ready.close()
        raise
    ready.send(None)
    ready.close()
    daemon.run()


class FakeDaemonTestCase(unittest.TestCase):
    DEVICES = ()

    @classmethod
    def setUpClass(cls):
        if os.environ.get('OPENRAZER_FAKE_TEST_BUS') != '1':
            raise unittest.SkipTest('Use scripts/ci/test-isolated.py; never run fake daemons on the desktop bus')
        if dbus.SessionBus().name_has_owner('org.razer'):
            raise RuntimeError('The isolated test bus already has an OpenRazer owner')
        cls._temporary = tempfile.TemporaryDirectory(prefix='openrazer-client-')
        cls.addClassCleanup(cls._temporary.cleanup)
        root = Path(cls._temporary.name)
        driver_dir, log_dir = root / 'driver', root / 'logs'
        cls._log_file = log_dir / 'razer.log'
        cls._fakes = {}
        for spec, serial in cls.DEVICES:
            device = FakeDevice(spec, serial=serial, tmp_dir=str(driver_dir))
            cls._fakes[serial] = device
            cls.addClassCleanup(device.close)
        context = multiprocessing.get_context('spawn')
        ready, child_ready = context.Pipe(duplex=False)
        cls.addClassCleanup(ready.close)
        cls.addClassCleanup(child_ready.close)
        cls._daemon_proc = context.Process(target=run_fake_daemon, args=(str(driver_dir), str(log_dir), child_ready))
        try:
            cls._daemon_proc.start()
        except BaseException:
            cls._daemon_proc.close()
            raise
        finally:
            child_ready.close()
        cls.addClassCleanup(cls.stop_daemon)
        if not ready.poll(10):
            raise RuntimeError('Fake daemon did not become ready')
        failure = ready.recv()
        if failure is not None:
            raise RuntimeError(failure)

    @classmethod
    def stop_daemon(cls):
        process = cls._daemon_proc
        if process.is_alive():
            try:
                os.kill(process.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            process.join(5)
        if process.is_alive():
            process.terminate()
            process.join(5)
        if process.is_alive():
            process.kill()
            process.join(5)
        exit_code = process.exitcode
        process.close()
        if exit_code != 0:
            raise AssertionError(f'Fake daemon exited with status {exit_code}')
        cls.check_daemon_log()

    @classmethod
    def check_daemon_log(cls):
        contents = cls._log_file.read_text()
        if any(marker in contents for marker in ('Traceback (most recent call last):', '| ERROR ', '| CRITICAL ')):
            raise AssertionError(contents)
