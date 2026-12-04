# SPDX-License-Identifier: GPL-2.0-or-later

"""Pairing-only physical endpoint: no inherited lighting, mode or child APIs."""

from concurrent.futures import Future

import dbus
import dbus.service

from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.misc.dock_pairing_replies import PairingReplies
from openrazer_daemon.misc.dock_pairing_types import MAX_TOKEN, PairingError


INTERFACE = 'razer.device.dock.pairing'


def encode_state(parent, value):
    return dbus.Dictionary({
        'schema_version': dbus.UInt32(1), 'parent_serial': dbus.String(parent.serial),
        'generation': dbus.UInt64(value.generation), 'operation': dbus.UInt64(value.operation),
        'phase': dbus.String(value.phase), 'busy': dbus.Boolean(value.busy),
        'candidates': dbus.Array(value.candidates, signature='q'),
        'identity_generation': dbus.UInt64(value.identity_generation), 'serial': dbus.String(value.serial),
    }, signature='sv')


class PairingDockService(DBusService):
    def __init__(self, registration, publication):
        self.registration = registration
        self._defer_dbus_registration = True
        self._candidate_publication = publication
        self.replies = PairingReplies(registration.state, registration.current)
        super().__init__('/org/razer/device/' + registration.serial)

    def register_parent(self, parent):
        self._parent = parent

    def _check(self):
        if not self.registration.current():
            raise PairingError('StaleRegistration')

    def _arguments(self, generation, operation):
        if (type(generation) not in (int, dbus.UInt64) or not 1 <= generation < MAX_TOKEN
                or type(operation) not in (int, dbus.UInt64) or not 0 <= operation < MAX_TOKEN):
            raise PairingError('InvalidArgument')
        return int(generation), int(operation)

    def _request(self, generation, operation, action, reply, failure):
        try:
            generation, operation = self._arguments(generation, operation)
        except PairingError as error:
            self._reject(error, reply, failure)
            return
        self.replies.submit(lambda: action(generation, operation), lambda value: encode_state(self.registration.identity, value), reply, failure)

    def _reject(self, error, reply, failure):
        def rejected():
            raise error
        self.replies.submit(rejected, lambda value: value, reply, failure)

    def _passive(self, action, reply, failure):
        def cached():
            self._check()
            future = Future()
            future.set_result(action())
            return future
        self.replies.submit(cached, lambda value: value, reply, failure)

    @dbus.service.method('razer.device.misc', out_signature='s', async_callbacks=('reply', 'failure'))
    def getSerial(self, reply, failure):
        self._passive(lambda: self.registration.serial, reply, failure)

    @dbus.service.method('razer.device.misc', out_signature='ai', async_callbacks=('reply', 'failure'))
    def getVidPid(self, reply, failure):
        self._passive(lambda: [0x1532, 0xa4], reply, failure)

    @dbus.service.method(INTERFACE, out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def getPairingCapabilities(self, reply, failure):
        self._passive(lambda: dbus.Dictionary({'schema_version': dbus.UInt32(1), 'initial_only': dbus.Boolean(True),
                                              'candidate_pid': dbus.UInt16(0xe8), 'requires_isolation': dbus.Boolean(True),
                                               'scan_interruption_ack': dbus.Boolean(True), 'cancel_is_local': dbus.Boolean(True)}, signature='sv'), reply, failure)

    @dbus.service.method(INTERFACE, out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def getPairingState(self, reply, failure):
        self._passive(lambda: encode_state(self.registration.identity, self.registration.owner.snapshot()), reply, failure)

    @dbus.service.method(INTERFACE, in_signature='tt', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def refreshPairing(self, generation, operation, reply, failure):
        self._request(generation, operation, self.registration.owner.refresh, reply, failure)

    @dbus.service.method(INTERFACE, in_signature='ttb', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def scanNearby(self, generation, operation, interruption_ack, reply, failure):
        if type(interruption_ack) not in (bool, dbus.Boolean) or not interruption_ack:
            self._reject(PairingError('InvalidArgument'), reply, failure)
            return
        self._request(generation, operation, lambda gen, op: self.registration.owner.scan(gen, op, True), reply, failure)

    @dbus.service.method(INTERFACE, in_signature='ttqb', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def pairNearby(self, generation, operation, pid, isolated, reply, failure):
        if type(pid) not in (int, dbus.UInt16) or pid != 0xe8 or type(isolated) not in (bool, dbus.Boolean) or not isolated:
            self._reject(PairingError('InvalidArgument'), reply, failure)
            return
        self._request(generation, operation, lambda gen, op: self.registration.owner.pair(gen, op, 0xe8, True), reply, failure)

    @dbus.service.method(INTERFACE, in_signature='tt', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def reconcilePairing(self, generation, operation, reply, failure):
        self._request(generation, operation, self.registration.owner.reconcile, reply, failure)

    @dbus.service.method(INTERFACE, in_signature='tt', out_signature='a{sv}', async_callbacks=('reply', 'failure'))
    def cancelPairing(self, generation, operation, reply, failure):
        def cancel(gen, op):
            future = Future()
            future.set_result(self.registration.owner.cancel(gen, op))
            return future
        self._request(generation, operation, cancel, reply, failure)
