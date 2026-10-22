# SPDX-License-Identifier: GPL-2.0-or-later

"""Selected Naga metadata encoder, not yet advertised by any device profile."""

import re

from openrazer_daemon.misc.device_identity import DeviceIdentity


def naga_transport_info(identity, physical_vid, physical_pid, device_pid):
    if not isinstance(identity, DeviceIdentity) or physical_vid != 0x1532:
        raise ValueError('A Naga transport needs a registered identity')
    route = identity.route
    if (type(identity.serial) is not str or not re.fullmatch(r'[A-Z0-9]{1,22}', identity.serial, re.ASCII)
            or type(identity.generation) is not int or not 1 <= identity.generation < (1 << 64)
            or any(type(value) is not int for value in (physical_vid, physical_pid, device_pid))
            or not re.fullmatch(rf'0003:1532:{physical_pid:04X}\.[0-9A-F]{{4}}', route.physical_id, re.ASCII)):
        raise ValueError('Invalid registered transport identity')
    if route.parent_serial is None:
        if physical_pid != device_pid or device_pid not in (0x00E7, 0x00E8):
            raise ValueError('Unsupported direct Naga route')
        transport = 'wired' if device_pid == 0x00E7 else 'hyperspeed'
    else:
        if (physical_pid != 0x00A4 or device_pid != 0x00E8 or route.slot != 1
                or not re.fullmatch(r'[A-Z0-9]{1,22}', route.parent_serial, re.ASCII)
                or route.parent_serial == identity.serial):
            raise ValueError('Unsupported dock child route')
        transport = 'mouse_dock_pro'
    return {
        'schema_version': 1, 'transport': transport,
        'physical_vid': physical_vid, 'physical_pid': physical_pid,
        'device_vid': 0x1532, 'device_pid': device_pid, 'serial': identity.serial,
        'parent_serial': route.parent_serial or '', 'slot': route.slot,
        'generation': identity.generation, 'device_mode_control': transport != 'mouse_dock_pro',
        'remapping_supported': transport != 'mouse_dock_pro',
    }


def naga_transport_info_dbus(identity, physical_vid, physical_pid, device_pid):
    # Explicit variant types: native Python ints otherwise marshal as Int32.
    # Validate from the exact registration, not a caller-supplied dictionary.
    import dbus
    info = naga_transport_info(identity, physical_vid, physical_pid, device_pid)
    encoders = {'schema_version': dbus.UInt32, 'slot': dbus.Byte, 'generation': dbus.UInt64,
                'device_mode_control': dbus.Boolean, 'remapping_supported': dbus.Boolean}
    for key in ('physical_vid', 'physical_pid', 'device_vid', 'device_pid'):
        encoders[key] = dbus.UInt16
    return dbus.Dictionary({key: encoders.get(key, dbus.String)(value) for key, value in info.items()}, signature='sv')
