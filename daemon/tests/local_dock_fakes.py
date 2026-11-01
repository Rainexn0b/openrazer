# SPDX-License-Identifier: GPL-2.0-or-later

"""Local owner fakes: no native buses, monitors, USB, sysfs or device nodes."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock


class Options:
    address = 'unix:path=/fake/local-owner'

    def preflight(self):
        pass


class Publication:
    def __init__(self, address, stopped):
        self.address, self.stopped = address, stopped
        self.trace = []
        self.closed = self.retired = False

    def acquire(self):
        self.trace.append('acquire')

    def retire(self):
        self.retired = True

    def close(self):
        self.trace.append('bus-close')
        self.closed = True


class Daemon:
    def __init__(self, options, publication, stopped):
        self.publication, self.stopped = publication, stopped
        self.closed = self.retired = self.failed = False

    def initialize(self):
        self.publication.trace.append('initialize')

    def begin_close(self):
        self.retired = True

    def close(self):
        self.publication.trace.append('daemon-close')
        self.closed = True


def native_bus():
    bus = Mock()
    bus.request_name.return_value = 1
    bus.get_unique_name.return_value = ':1.234'
    bus.get_name_owner.return_value = ':1.234'
    bus.get_is_connected.return_value = True
    return bus


class Export:
    def __init__(self):
        self._locations = []

    def add_to_connection(self, bus, path):
        self._locations.append((bus, path))

    def remove_from_connection(self):
        self._locations.clear()


class Monitor:
    def __init__(self):
        self.opened = self.started = self.closed = False
        self.context = Mock()
        self.context.list_devices.return_value = []

    def open(self):
        self.opened = True

    def start(self):
        self.started = True

    def close(self):
        self.closed = True


def wait(test, event):
    test.assertTrue(event.wait(3), 'Owned fake barrier did not progress')


def wait_done(test, owner):
    wait(test, owner.done)
    if owner.worker is not None and owner.worker.ident is not None:
        owner.worker.join(3)
        test.assertFalse(owner.worker.is_alive())


def gate():
    return SimpleNamespace(entered=threading.Event(), release=threading.Event())
