# SPDX-License-Identifier: GPL-2.0-or-later

"""Inert logical dock child; only explicit DockLifecycle callers can publish it.

No RazerDevice inheritance: no receiver monitor, startup restore, battery polling,
mode command, effect sync, or close-time device query. Settings advertisements are
deferred until async dispatch and requested/observed persistence are implemented.
"""

import dbus
import dbus.service

from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.misc.transport import naga_transport_info_dbus


class DockNagaService(DBusService):
    DEVICE_ROLE = 'logical'

    def __init__(self, session, ready, driver_version):
        if not callable(ready) or type(driver_version) is not str or not driver_version:
            raise ValueError('A dock child needs readiness and cached driver version')
        self._session = session
        self._ready = ready
        self._driver_version = driver_version
        self._registration = None
        self._closed = False
        self.additional_interfaces = []
        self._defer_dbus_registration = True
        super().__init__('/org/razer/device/' + session.target.serial)

    def _identity(self):
        identity = self._ready()
        if self._closed or identity is None or identity is not self._registration:
            raise dbus.DBusException('Dock child route is not confirmed and ready', name='org.razer.Error.NotReady')
        return identity

    def register_parent(self, parent):
        if self._registration is not None and self._registration is not parent.identity:
            raise ValueError('A dock service cannot be rebound to another registration')
        self._registration = parent.identity

    def notify(self, _message):
        pass  # Physical accessory effects do not propagate into this child.

    def close(self):
        self._closed = True

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getSerial(self):
        return self._identity().serial

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceName(self):
        self._identity()
        return 'Razer Naga V3 Pro (Mouse Dock Pro)'

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceType(self):
        self._identity()
        return 'mouse'

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDriverVersion(self):
        self._identity()
        return self._driver_version

    @dbus.service.method('razer.device.misc', out_signature='ai')
    def getVidPid(self):
        self._identity()
        return [0x1532, 0x00A4]

    @dbus.service.method('razer.device.misc', out_signature='a{sv}')
    def getTransportInfo(self):
        return naga_transport_info_dbus(self._identity(), 0x1532, 0x00A4, 0x00E8)

    @dbus.service.method('razer.device.misc', out_signature='b')
    def hasMatrix(self):
        self._identity()
        return False

    @dbus.service.method('razer.device.misc', out_signature='b')
    def hasDedicatedMacroKeys(self):
        self._identity()
        return False

    @dbus.service.method('razer.device.misc', out_signature='s')
    def getDeviceMode(self):
        raise dbus.DBusException('Mouse mode control is unsupported on the dock route', name='org.razer.Error.NotSupported')

    @dbus.service.method('razer.device.misc', in_signature='yy')
    def setDeviceMode(self, _mode, _parameter):
        raise dbus.DBusException('Mouse mode control is unsupported on the dock route', name='org.razer.Error.NotSupported')
