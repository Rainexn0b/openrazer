# SPDX-License-Identifier: GPL-2.0-or-later

"""
Daemon class

This class is the main core of the daemon, this serves a basic dbus module to control the main bit of the daemon
"""
__version__ = '3.12.1'

import configparser
import logging
import logging.handlers
import os
import re
import sys
import signal
import time
import setproctitle
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib
from pyudev import Context, Monitor, MonitorObserver
import grp
import getpass
import json
import threading
from types import SimpleNamespace

import openrazer_daemon.hardware
from openrazer_daemon.hardware.device_base import DeviceNotReadyError
from openrazer_daemon.dbus_services.service import DBusService
from openrazer_daemon.device import DeviceCollection
from openrazer_daemon.misc.screensaver_monitor import ScreensaverMonitor
from openrazer_daemon.misc.autosave_persistence import PersistenceAutoSave
from openrazer_daemon.misc.device_lifecycle import (
    DeviceLifecycle, DiscoveryCancelled, DiscoveryEvent,
    construct_device, read_registration_serial, release_device,
)


DEVICE_RETRY_FAST_INTERVAL = 2
DEVICE_RETRY_FAST_LIMIT = 15
DEVICE_RETRY_SLOW_INTERVAL = 30


class RazerDaemon(DBusService):
    """
    Daemon class

    This class sets up the main run loop which serves DBus messages. The logger is initialised
    in this module as well as finding and initialising devices.

    Serves the following functions via DBus
    * getDevices - Returns a list of serial numbers
    * enableTurnOffOnScreensaver - Starts/Continues the run loop on the screensaver thread
    * disableTurnOffOnScreensaver - Pauses the run loop on the screensaver thread
    """

    def __init__(self, verbose=False, log_dir=None, console_log=False, run_dir=None, config_file=None, persistence_file=None, test_dir=None, *, _candidate_receivers=False, _candidate_docks=False, _candidate_dock_settings=False, _candidate_dock_intent_path=None):

        # Private embedding/test opt-in only. No CLI/config/default activation.
        if any(type(flag) is not bool for flag in (_candidate_receivers, _candidate_docks, _candidate_dock_settings)):
            raise ValueError('Candidate opt-ins must be booleans')
        if _candidate_dock_settings:
            from openrazer_daemon.misc.dock_cohort import validate_path
            if not _candidate_docks:
                raise ValueError('Candidate settings require candidate dock discovery')
            validate_path(_candidate_dock_intent_path)
        elif _candidate_dock_intent_path is not None:
            raise ValueError('Candidate intent path requires explicit settings opt-in')
        self._candidate_receivers_requested = _candidate_receivers
        self._candidate_docks_requested = _candidate_docks
        self._candidate_dock_settings_requested = _candidate_dock_settings
        self._candidate_dock_intent_path = _candidate_dock_intent_path

        setproctitle.setproctitle('openrazer-daemon')  # pylint: disable=no-member

        # Expanding ~ as python doesn't do it by default, also creating dirs if needed
        try:
            if log_dir is not None:
                log_dir = os.path.expanduser(log_dir)
                os.makedirs(log_dir, exist_ok=True)
            if run_dir is not None:
                run_dir = os.path.expanduser(run_dir)
                os.makedirs(run_dir, exist_ok=True)
        except NotADirectoryError as e:
            print("Failed to create {}".format(e.filename), file=sys.stderr)
            sys.exit(1)

        if config_file is not None:
            config_file = os.path.expanduser(config_file)
            if not os.path.exists(config_file):
                print("Config file {} does not exist.".format(config_file), file=sys.stderr)
                sys.exit(1)

        if persistence_file is not None:
            persistence_file = os.path.expanduser(persistence_file)
            if not os.path.exists(persistence_file):
                print("Persistence file {} does not exist.".format(persistence_file), file=sys.stderr)
                sys.exit(1)

        self._test_dir = test_dir
        self._run_dir = run_dir

        self._config_file = config_file
        self._config = configparser.ConfigParser()
        self.read_config(config_file)

        # Logging
        log_level = logging.INFO
        if verbose or self._config.getboolean('General', 'verbose_logging'):
            log_level = logging.DEBUG
        self.logger = self._create_logger(log_dir, log_level, console_log)

        self._persistence_file = persistence_file
        self._persistence = configparser.ConfigParser()
        self._persistence.status = {"changed": False}
        self.read_persistence(persistence_file)

        # map of vid+pid to counter for serial numbers for unknown devices
        self._unknown_serial_counter: dict[tuple[int, int], int] = {}

        # Check for plugdev group
        if not self._check_plugdev_group():
            self.logger.critical("User is not a member of the plugdev group")
            self.logger.critical("Please run the command 'sudo gpasswd -a $USER plugdev' and then reboot!")
            sys.exit(1)

        # Setup DBus to use gobject main loop
        dbus.mainloop.glib.threads_init()
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        super().__init__('/org/razer')

        self._init_signals()
        self._main_loop = GLib.MainLoop()

        # Listen for input events from udev
        self._init_udev_monitor()

        # Load Classes
        self._device_classes = openrazer_daemon.hardware.get_device_classes()

        self.logger.info("Initialising Daemon (v%s). Pid: %d", __version__, os.getpid())
        self._init_screensaver_monitor()

        self._razer_devices = DeviceCollection()
        self._init_device_lifecycle()
        self._udev_collection_lock = threading.Lock()
        self._load_devices(first_run=True)

        # Add DBus methods
        methods = {
            # interface, method, callback, in-args, out-args
            ('razer.devices', 'getDevices', self.get_serial_list, None, 'as'),
            ('razer.devices', 'supportedDevices', self.supported_devices, None, 's'),
            ('razer.devices', 'enableTurnOffOnScreensaver', self.enable_turn_off_on_screensaver, 'b', None),
            ('razer.devices', 'getOffOnScreensaver', self.get_off_on_screensaver, None, 'b'),
            ('razer.devices', 'syncEffects', self.sync_effects, 'b', None),
            ('razer.devices', 'getSyncEffects', self.get_sync_effects, None, 'b'),
            ('razer.daemon', 'version', self.version, None, 's'),
            ('razer.daemon', 'stop', self.stop, None, None),
        }

        for m in methods:
            self.logger.debug("Adding {}.{} method to DBus".format(m[0], m[1]))
            self.add_dbus_method(m[0], m[1], m[2], in_signature=m[3], out_signature=m[4])

        self._collecting_udev = False
        self._collecting_udev_devices = []

        self._init_autosave_persistence()

        # TODO remove
        self.sync_effects(self._config.getboolean('Startup', 'sync_effects_enabled'))
        # TODO ======

    @dbus.service.signal('razer.devices')
    def device_removed(self):
        self.logger.debug("Emitted Device Remove Signal")

    @dbus.service.signal('razer.devices')
    def device_added(self):
        self.logger.debug("Emitted Device Added Signal")

    def _create_logger(self, log_dir, log_level, want_console_log):
        """
        Initializes a logger and returns it.

        :param log_dir: If not None, specifies the directory to create the
        log file in
        :param log_level: The log level of messages to print
        :param want_console_log: True if we should print to the console

        :rtype:logging.Logger
        """
        logger = logging.getLogger('razer')
        logger.setLevel(log_level)
        formatter = logging.Formatter('%(asctime)s | %(name)-30s | %(levelname)-8s | %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
        # Don't propagate to default logger
        logger.propagate = 0

        if want_console_log:
            console_logger = logging.StreamHandler()
            console_logger.setLevel(log_level)
            console_logger.setFormatter(formatter)
            logger.addHandler(console_logger)

        if log_dir is not None:
            log_file = os.path.join(log_dir, 'razer.log')
            file_logger = logging.handlers.RotatingFileHandler(log_file, maxBytes=1048576, backupCount=1)  # 1 MiB
            file_logger.setLevel(log_level)
            file_logger.setFormatter(formatter)
            logger.addHandler(file_logger)

        return logger

    def _check_plugdev_group(self):
        """
        Check if the user is a member of the plugdev group. For the root
        user, this always returns True

        :rtype: bool
        """
        if getpass.getuser() == 'root':
            return True

        try:
            return grp.getgrnam('plugdev').gr_gid in os.getgroups()
        except KeyError:
            pass

        return False

    def _init_udev_monitor(self):
        self._udev_context = Context()
        udev_monitor = Monitor.from_netlink(self._udev_context)
        udev_monitor.filter_by(subsystem='hid')
        self._udev_observer = MonitorObserver(udev_monitor, callback=self._udev_input_event, name='device-monitor')

    def _init_screensaver_monitor(self):
        try:
            self._screensaver_monitor = ScreensaverMonitor(self)
            self._screensaver_monitor.monitoring = self._config.getboolean('Startup', 'devices_off_on_screensaver')
        except dbus.exceptions.DBusException as e:
            self.logger.error("Failed to init ScreensaverMonitor: {}".format(e))

    def _init_autosave_persistence(self):
        if not self._persistence:
            self.logger.debug("Persistence unspecified. Will not create auto save thread")
            return

        self._autosave_persistence = PersistenceAutoSave(self._persistence, self._persistence_file, self._persistence.status, self.logger, 10, self.write_persistence)
        self._autosave_persistence.thread = threading.Thread(target=self._autosave_persistence.watch)
        self._autosave_persistence.thread.daemon = True
        self._autosave_persistence.thread.start()

    def _init_signals(self):
        """
        Heinous hack to properly handle signals on the mainloop. Necessary
        if we want to use the mainloop run() functionality.
        """
        def signal_action(signum):
            """
            Action to take when a signal is trapped
            """
            self.quit(signum)

        def idle_handler():
            """
            GLib idle handler to propagate signals
            """
            GLib.idle_add(signal_action, priority=GLib.PRIORITY_HIGH)

        def handler(*args):
            """
            Unix signal handler
            """
            signal_action(args[0])

        def install_glib_handler(sig):
            """
            Choose a compatible method and install the handler
            """
            unix_signal_add = None

            if hasattr(GLib, "unix_signal_add"):
                unix_signal_add = GLib.unix_signal_add
            elif hasattr(GLib, "unix_signal_add_full"):
                unix_signal_add = GLib.unix_signal_add_full

            if unix_signal_add:
                unix_signal_add(GLib.PRIORITY_HIGH, sig, handler, sig)
            else:
                print("Can't install GLib signal handler!")

        for sig in signal.SIGINT, signal.SIGTERM, signal.SIGHUP:
            signal.signal(sig, idle_handler)
            GLib.idle_add(install_glib_handler, sig, priority=GLib.PRIORITY_HIGH)

    def read_config(self, config_file):
        """
        Read in the config file and set the defaults

        :param config_file: Config file
        :type config_file: str or None
        """
        # Generate sections as trying to access a value even if a default exists will die if the section does not
        for section in ('General', 'Startup'):
            self._config[section] = {}

        self._config['General'] = {
            'verbose_logging': False,
        }
        self._config['Startup'] = {
            'sync_effects_enabled': True,
            'devices_off_on_screensaver': True,
            'restore_persistence': True,
            'persistence_dual_boot_quirk': False,
        }

        if config_file is not None and os.path.exists(config_file):
            self._config.read(config_file)

        # Compatibility to older configs
        if 'mouse_battery_notifier' in self._config['Startup']:
            self._config['Startup']['battery_notifier'] = self._config['Startup']['mouse_battery_notifier']
        if 'mouse_battery_notifier_freq' in self._config['Startup']:
            self._config['Startup']['battery_notifier_freq'] = self._config['Startup']['mouse_battery_notifier_freq']

    def read_persistence(self, persistence_file):
        """
        Read the persistence file and set states into memory

        :param persistence_file: Persistence file
        :type persistence_file: str or None
        """
        if persistence_file is not None and os.path.exists(persistence_file):
            try:
                self._persistence.read(persistence_file)
            except (configparser.Error, UnicodeDecodeError):
                self.logger.warning('Failed to read persistence config, resetting!', exc_info=True)
                with open(persistence_file, "w") as f:
                    f.writelines("")

    def write_persistence(self, persistence_file):
        with self._persistence_lock:
            self._write_persistence(persistence_file, list(self._razer_devices))

    def _write_persistence(self, persistence_file, devices):
        """
        Write in the persistence file

        :param persistence_file: Persistence file
        :type persistence_file: str or None
        """
        if not persistence_file:
            return

        self.logger.debug('Writing persistence config')

        for device in devices:
            if getattr(device.dbus, 'DEVICE_ROLE', 'physical') == 'logical':
                continue
            self._persistence[device.dbus.storage_name] = {}
            if 'set_dpi_xy' in device.dbus.METHODS or 'set_dpi_xy_byte' in device.dbus.METHODS:
                dpi_x = int(device.dbus.dpi[0])
                dpi_y = int(device.dbus.dpi[1])
                # When Y is not greater than 0 check for a DPI X only device, a device with 'available_dpi' and a Y value of 0
                if dpi_x > 0 and (dpi_y > 0 or ('available_dpi' in device.dbus.METHODS and dpi_y == 0)):
                    self._persistence[device.dbus.storage_name]['dpi_x'] = str(dpi_x)
                    self._persistence[device.dbus.storage_name]['dpi_y'] = str(dpi_y)

            if 'set_poll_rate' in device.dbus.METHODS:
                self._persistence[device.dbus.storage_name]['poll_rate'] = str(device.dbus.poll_rate)

            for i in device.dbus.ZONES:
                if device.dbus.zone[i]["present"]:
                    self._persistence[device.dbus.storage_name][i + '_active'] = str(device.dbus.zone[i]["active"])
                    self._persistence[device.dbus.storage_name][i + '_brightness'] = str(device.dbus.zone[i]["brightness"])
                    self._persistence[device.dbus.storage_name][i + '_effect'] = device.dbus.zone[i]["effect"]
                    self._persistence[device.dbus.storage_name][i + '_colors'] = ' '.join(str(i) for i in device.dbus.zone[i]["colors"])
                    self._persistence[device.dbus.storage_name][i + '_speed'] = str(device.dbus.zone[i]["speed"])
                    self._persistence[device.dbus.storage_name][i + '_wave_dir'] = str(device.dbus.zone[i]["wave_dir"])

        with open(persistence_file, 'w') as cf:
            self._persistence.write(cf)

    def get_off_on_screensaver(self):
        """
        Returns if turn off on screensaver

        :return: Result
        :rtype: bool
        """
        return self._screensaver_monitor.monitoring

    def enable_turn_off_on_screensaver(self, enable):
        """
        Enable the turning off of devices when the screensaver is active
        """
        self._screensaver_monitor.monitoring = enable

    def supported_devices(self):
        result = {cls.__name__: (cls.USB_VID, cls.USB_PID) for cls in self._device_classes}

        return json.dumps(result)

    def version(self):
        """
        Get the daemon version

        :return: Version string
        :rtype: str
        """
        return __version__

    def suspend_devices(self):
        """
        Suspend all devices
        """
        for device in self._razer_devices:
            if getattr(device.dbus, 'DEVICE_ROLE', 'physical') != 'logical':
                device.dbus.suspend_device()

    def resume_devices(self):
        """
        Resume all devices
        """
        for device in self._razer_devices:
            if getattr(device.dbus, 'DEVICE_ROLE', 'physical') != 'logical':
                device.dbus.resume_device()

    def get_serial_list(self):
        """
        Get list of devices serials
        """
        serial_list = self._razer_devices.serials()
        self.logger.debug('DBus called get_serial_list')
        return serial_list

    def sync_effects(self, enabled):
        """
        Sync the effects across the devices

        :param enabled: True to sync effects
        :type enabled: bool
        """
        # Todo perhaps move logic to device collection
        for device in self._razer_devices.devices:
            if getattr(device.dbus, 'DEVICE_ROLE', 'physical') != 'logical':
                device.dbus.effect_sync = enabled

    def get_sync_effects(self):
        """
        Sync the effects across the devices

        :return: True if any devices sync effects
        :rtype: bool
        """
        result = False

        for device in self._razer_devices.devices:
            if getattr(device.dbus, 'DEVICE_ROLE', 'physical') != 'logical':
                result |= device.dbus.effect_sync

        return result

    def _load_devices(self, first_run=False):
        """
        Go through supported devices and load them

        Loops through the available hardware classes, loops through
        each device in the system and adds it if needs be.
        """
        if first_run:
            # Just some pretty output
            max_name_len = max([len(cls.__name__) for cls in self._device_classes]) + 2
            for cls in self._device_classes:
                format_str = 'Loaded device specification: {0:-<' + str(max_name_len) + '} ({1:04x}:{2:04X})'

                self.logger.debug(format_str.format(cls.__name__ + ' ', cls.USB_VID, cls.USB_PID))

        if self._test_dir is not None:
            device_list = os.listdir(self._test_dir)
            test_mode = True
        else:
            device_list = list(self._udev_context.list_devices(subsystem='hid'))
            test_mode = False

        device_number = 0
        for device in device_list:

            for device_class in self._device_classes:
                # Interoperability between generic list of 0000:0000:0000.0000 and pyudev
                if test_mode:
                    sys_name = device
                    sys_path = os.path.join(self._test_dir, device)
                else:
                    sys_name = device.sys_name
                    sys_path = device.sys_path

                if sys_name in self._razer_devices:
                    continue

                if device_class.match(sys_name, sys_path):  # Check it matches sys/ ID format and has device_type file
                    self.logger.info('Found device.%d: %s', device_number, sys_name)

                    # TODO add testdir support
                    # Basically find the other usb interfaces
                    device_match = sys_name.split('.')[0]
                    additional_interfaces = []
                    if not test_mode:
                        double_device = False
                        for alt_device in self._razer_devices:
                            if getattr(alt_device.dbus, 'DEVICE_ROLE', 'physical') == 'logical':
                                continue
                            if device_match in alt_device.device_id and alt_device.device_id != sys_name and sys_path in alt_device.dbus.additional_interfaces:
                                self.logger.warning('BUG: Device %s has already been found with interface %s. Skipping', sys_name, alt_device.device_id)
                                double_device = True
                        if double_device:
                            continue

                        for alt_device in device_list:
                            if device_match in alt_device.sys_name and alt_device.sys_name != sys_name:
                                additional_interfaces.append(alt_device.sys_path)

                    # Checking permissions
                    test_file = os.path.join(sys_path, 'device_type')
                    file_group_id = os.stat(test_file).st_gid
                    file_group_name = grp.getgrgid(file_group_id)[0]

                    if os.getgid() != file_group_id and file_group_name != 'plugdev':
                        self.logger.critical("Could not access {0}/device_type, file is not owned by plugdev".format(sys_path))
                        break

                    candidate = SimpleNamespace(sys_name=sys_name, sys_path=sys_path) if test_mode else device
                    if self._add_device(candidate, additional_interfaces=sorted(additional_interfaces),
                                        _startup=True, _device_class=device_class, _device_number=device_number):
                        device_number += 1

    def _init_device_lifecycle(self):
        self._lifecycle = DeviceLifecycle()
        self._device_lock = self._lifecycle.lock
        self._pending_device_retries = self._lifecycle.pending_retries
        self._persistence_lock = threading.RLock()
        self._stopping = False
        self._candidate_receiver_lifecycle = None
        self._candidate_receiver_announced = {}
        self._candidate_dock_discovery = None
        self._candidate_dock_announced = {}
        self._candidate_changes = {}
        self._candidate_change_queued = False
        if getattr(self, '_candidate_receivers_requested', False):
            from openrazer_daemon.misc.receiver_lifecycle import ReceiverLifecycle
            self._candidate_receiver_lifecycle = ReceiverLifecycle(self._lifecycle, self._razer_devices, logger=self.logger)
        if getattr(self, '_candidate_docks_requested', False):
            from openrazer_daemon.misc.dock_discovery import DockDiscovery
            cohort = None
            if getattr(self, '_candidate_dock_settings_requested', False):
                from openrazer_daemon.misc.dock_cohort import DockSettingsCohort
                cohort = DockSettingsCohort(self._lifecycle, self._candidate_dock_intent_path,
                                            forbidden_paths=(getattr(self, '_config_file', None), getattr(self, '_persistence_file', None)))
            self._candidate_dock_discovery = DockDiscovery(self._lifecycle, self._razer_devices, logger=self.logger,
                                                           changed=self._candidate_devices_changed, settings_cohort=cohort)

    def _uses_candidate_dock(self, device, device_class=None):
        if getattr(self, '_candidate_dock_discovery', None) is None:
            return False
        from openrazer_daemon.hardware.accessory import RazerMouseDockPro
        return ((device_class is RazerMouseDockPro or (device_class is None and RazerMouseDockPro in self._device_classes))
                and re.fullmatch(r'0003:1532:00A4\.[0-9A-F]{4}', device.sys_name, re.ASCII) is not None)

    def _candidate_devices_changed(self, added, identity):
        # Lifecycle hooks are I/O-free, under the collection lock. Bound queued
        # GLib work by route, not by notification volume or retired generations.
        with self._device_lock:
            if self._stopping:
                return
            self._candidate_changes[identity.route.device_id] = (added, identity)
            if self._candidate_change_queued:
                return
            self._candidate_change_queued = True

        def notify():
            signals = []
            with self._device_lock:
                pending = list(self._candidate_changes.values())
                self._candidate_changes.clear()
                self._candidate_change_queued = False
                if self._stopping:
                    return False
                tables = (self._candidate_receiver_announced, self._candidate_dock_announced)
                for adding, record in pending:
                    key = record.route.device_id
                    if adding:
                        if not self._razer_devices.is_current(record):
                            continue
                        for table in tables:
                            for route, previous in list(table.items()):
                                if previous is not record and (previous.serial == record.serial or route == key):
                                    del table[route]
                                    signals.append(False)
                        table = tables[0] if record.route.parent_serial is None and ':00E8.' in key else tables[1]
                        if table.get(key) is not record:
                            table[key] = record
                            signals.append(True)
                    else:
                        for table in tables:
                            if table.get(key) is record:
                                del table[key]
                                signals.append(False)
            for adding in signals:
                if adding:
                    self.device_added()
                else:
                    self.device_removed()
            return False
        GLib.idle_add(notify)

    def _queue_candidate_dock(self, device, epoch, additional_interfaces, device_number):
        with self._device_lock:
            future = self._candidate_dock_discovery.register(
                epoch, device_path=device.sys_path, device_number=len(self._razer_devices) if device_number is None else device_number,
                config=self._config, persistence=self._persistence, testing=self._test_dir is not None,
                additional_interfaces=additional_interfaces, additional_methods=[], unknown_serial_counter=self._unknown_serial_counter)

        def completed(result):
            try:
                result.result()
            except DiscoveryCancelled:
                pass
            except Exception as error:
                self.logger.warning('Could not register candidate dock: %s', error)
        future.add_done_callback(completed)
        return future  # Deferred startup publishes through the same added hook.

    def _uses_candidate_receiver(self, device, device_class=None):
        if getattr(self, '_candidate_receiver_lifecycle', None) is None:
            return False
        from openrazer_daemon.hardware.mouse import RazerNagaV3ProWireless
        return ((device_class is RazerNagaV3ProWireless or (device_class is None and RazerNagaV3ProWireless in self._device_classes))
                and re.fullmatch(r'0003:1532:00E8\.[0-9A-F]{4}', device.sys_name, re.ASCII) is not None)

    def _candidate_receiver_done(self, future, *, added, startup=False, removed_identity=None):
        try:
            identity = future.result()
        except DiscoveryCancelled:
            return
        except Exception as error:
            self.logger.warning('Could not %s candidate receiver: %s', 'register' if added else 'remove', error)
            return
        if startup:
            with self._device_lock:
                if self._razer_devices.is_current(identity):
                    self._candidate_receiver_announced[identity.route.device_id] = identity
            return
        if getattr(self, '_candidate_dock_discovery', None) is not None:
            self._candidate_devices_changed(added, identity if added else removed_identity)
            return

        def notify():
            with self._device_lock:
                if self._stopping or (added and not self._razer_devices.is_current(identity)):
                    return False
                if added:
                    key = identity.route.device_id
                    if self._candidate_receiver_announced.get(key) is identity:
                        return False
                    self._candidate_receiver_announced[key] = identity
                elif self._candidate_receiver_announced.get(removed_identity.route.device_id) is removed_identity:
                    del self._candidate_receiver_announced[removed_identity.route.device_id]
            if added:
                self.device_added()
            else:
                self.device_removed()
            return False
        GLib.idle_add(notify)

    def _queue_candidate_receiver(self, device, epoch, additional_interfaces, startup, device_number):
        with self._device_lock:
            number = len(self._razer_devices) if device_number is None else device_number
            future = self._candidate_receiver_lifecycle.register(
                epoch, device_path=device.sys_path, device_number=number, config=self._config,
                persistence=self._persistence, testing=self._test_dir is not None,
                additional_interfaces=additional_interfaces, additional_methods=[],
                unknown_serial_counter=self._unknown_serial_counter)
        future.add_done_callback(lambda completed: self._candidate_receiver_done(completed, added=True, startup=startup))
        return future

    def _construct_device(self, device_class, sys_path, device_number, additional_interfaces, epoch=None):
        reserve = None if epoch is None else lambda serial: self._lifecycle.reserve_serial(epoch, serial, self._razer_devices)
        quarantine = None if epoch is None else lambda device: self._lifecycle.quarantine(epoch, device)
        return construct_device(device_class, epoch=epoch, reserve_serial=reserve,
                                quarantine=quarantine,
                                device_path=sys_path, device_number=device_number, config=self._config,
                                persistence=self._persistence, testing=self._test_dir is not None,
                                additional_interfaces=additional_interfaces, additional_methods=[],
                                unknown_serial_counter=self._unknown_serial_counter)

    def _register_device(self, sys_name, razer_device, startup=False, epoch=None):
        try:
            device_serial = read_registration_serial(razer_device, attempts=3 if startup else 1,
                                                     retry_delay=0.1 if startup else 0)
            if not device_serial:
                logging.warning("Could not get serial for device {0}. Skipping".format(sys_name))
                self._rollback_device(razer_device, epoch)
                return False
            if epoch is not None:
                self._lifecycle.reserve_serial(epoch, device_serial, self._razer_devices)
            if isinstance(razer_device, DBusService):
                razer_device._publish_dbus()
            if epoch is None:
                self._razer_devices.add(sys_name, device_serial, razer_device)
            else:
                with self._device_lock:
                    if not self._lifecycle.current(epoch):
                        raise DiscoveryCancelled()
                    self._razer_devices.add(sys_name, device_serial, razer_device)
                    epoch.published = True
                    if isinstance(razer_device, DBusService):
                        razer_device._construction_guard = None
        except BaseException:
            self._rollback_device(razer_device, epoch)
            raise
        if not startup:
            self.device_added()
        return True

    def _rollback_device(self, device, epoch):
        if not release_device(device, rollback=True) and epoch is not None:
            self._lifecycle.quarantine(epoch, device)

    def _schedule_device_retry(self, device, retry_count, additional_interfaces, err, epoch=None):
        with self._device_lock:
            sys_name = device.sys_name
            if self._stopping:
                return
            if epoch is not None and not self._lifecycle.current(epoch):
                return

            if sys_name in self._pending_device_retries:
                return

            if retry_count < DEVICE_RETRY_FAST_LIMIT:
                retry_interval = DEVICE_RETRY_FAST_INTERVAL
                self.logger.warning("Device %s is not ready: %s. Retrying in %d seconds (%d/%d)",
                                    sys_name, err, retry_interval, retry_count + 1, DEVICE_RETRY_FAST_LIMIT)
            else:
                retry_interval = DEVICE_RETRY_SLOW_INTERVAL
                log_method = self.logger.warning if retry_count == DEVICE_RETRY_FAST_LIMIT else self.logger.debug
                log_method("Device %s is still not ready: %s. Retrying in %d seconds",
                           sys_name, err, retry_interval)

            retry_token = SimpleNamespace(epoch=epoch)
            retry = threading.Timer(retry_interval, self._retry_add_device,
                                    args=(device, retry_count + 1, additional_interfaces, retry_token))
            retry.daemon = True
            self._pending_device_retries[sys_name] = (retry_token, retry)
            self._lifecycle.workers.add(retry)
            try:
                retry.start()
            except BaseException:
                del self._pending_device_retries[sys_name]
                self._lifecycle.workers.discard(retry)
                raise

    def _retry_add_device(self, device, retry_count, additional_interfaces, retry_token):
        try:
            with self._device_lock:
                pending_retry = self._pending_device_retries.get(device.sys_name)
                if pending_retry is None or pending_retry[0] is not retry_token:
                    return
                del self._pending_device_retries[device.sys_name]
                epoch = retry_token.epoch
            if not self._stopping and os.path.exists(device.sys_path):
                self._add_device(device, retry_count, additional_interfaces, _epoch=epoch)
        finally:
            with self._device_lock:
                self._lifecycle.workers.discard(threading.current_thread())

    def _add_device(self, device, retry_count=0, additional_interfaces=None, *,
                    _epoch=None, _startup=False, _device_class=None, _device_number=None):
        """
        Add device event from udev

        :param device: Udev Device
        :type device: pyudev.device._device.Device
        :param retry_count: Number of previous attempts to add this device
        :type retry_count: int
        :param additional_interfaces: Additional USB interface paths for this device
        :type additional_interfaces: list[str] | None
        """
        if isinstance(device, DiscoveryEvent):
            _epoch, device = device.epoch, device.device
        epoch = _epoch if _epoch is not None else self._lifecycle.observe(device)
        if epoch is None:
            return False
        if self._uses_candidate_dock(device, _device_class):
            return self._queue_candidate_dock(device, epoch, additional_interfaces, _device_number)
        if self._uses_candidate_receiver(device, _device_class):
            return self._queue_candidate_receiver(device, epoch, additional_interfaces, _startup, _device_number)
        with self._lifecycle.gate(device.sys_name):
            with self._device_lock:
                if (not self._lifecycle.current(epoch) or epoch.sys_path != device.sys_path
                        or device.sys_name in self._pending_device_retries
                        or device.sys_name in self._razer_devices):
                    return False
                done = threading.Event()
                self._lifecycle.inflight[done] = (threading.current_thread(), done)
                device_number = len(self._razer_devices) if _device_number is None else _device_number
            registered = False
            try:
                classes = [_device_class] if _device_class is not None else self._device_classes
                for device_class in classes:
                    if device_class.match(device.sys_name, device.sys_path):
                        if not _startup and epoch.cancelled.wait(0.2):
                            return False
                        epoch.check()
                        razer_device = self._construct_device(device_class, device.sys_path, device_number, additional_interfaces, epoch)
                        self.logger.info('Found valid device.%d: %s', device_number, device.sys_name)
                        registered = self._register_device(device.sys_name, razer_device, startup=_startup, epoch=epoch)
                        return registered
                    if not _startup:
                        with self._device_lock:
                            device_match = device.sys_name.split('.')[0]
                            for sibling in self._razer_devices:
                                if getattr(sibling.dbus, 'DEVICE_ROLE', 'physical') == 'logical':
                                    continue
                                if device_match in sibling.device_id and sibling.device_id != device.sys_name:
                                    if device.sys_path not in sibling.dbus.additional_interfaces:
                                        sibling.dbus.additional_interfaces.append(device.sys_path)
                                        return False
            except DiscoveryCancelled:
                return False
            except DeviceNotReadyError as err:
                if _startup and self._test_dir is not None:
                    raise
                self._schedule_device_retry(device, retry_count, additional_interfaces, err, epoch)
            finally:
                if not epoch.published:
                    self._lifecycle.release_claim(epoch)
                with self._device_lock:
                    self._lifecycle.inflight.pop(done, None)
                    done.set()
        return False

    def _remove_device(self, device):
        """
        Remove device event from udev

        :param device: Udev Device
        :type device: pyudev.device._device.Device
        """
        with self._device_lock:
            if self._stopping:
                return
            docks = getattr(self, '_candidate_dock_discovery', None)
            dock_epoch = None if docks is None else docks.epoch_for_route(device.sys_name)
            if dock_epoch is not None:
                return docks.detach(dock_epoch)
            candidates = getattr(self, '_candidate_receiver_lifecycle', None)
            candidate_epoch = None if candidates is None else candidates.epoch_for_route(device.sys_name)
            if candidate_epoch is not None:
                identity = candidates.identity(candidate_epoch)
                notify = identity is not None and self._razer_devices.is_current(identity)
                future = candidates.detach(candidate_epoch)
                if notify:
                    future.add_done_callback(lambda completed: self._candidate_receiver_done(completed, added=False, removed_identity=identity))
                return future
            epoch = self._lifecycle.retire(device.sys_name)
            pending_retry = self._pending_device_retries.pop(device.sys_name, None)
            try:
                removed = self._razer_devices[device.sys_name]
            except IndexError:
                removed = None
            if removed is not None:
                del self._razer_devices[removed.device_id]
                done = threading.Event()
                self._lifecycle.inflight[done] = (threading.current_thread(), done)
        if pending_retry is not None:
            pending_retry[1].cancel()
            if pending_retry[1] is not threading.current_thread() and pending_retry[1].ident is not None:
                pending_retry[1].join()
            with self._device_lock:
                self._lifecycle.workers.discard(pending_retry[1])
        if removed is None:
            return
        try:
            with self._lifecycle.gate(device.sys_name):
                try:
                    if not release_device(removed.dbus, logger=self.logger) and epoch is not None:
                        self._lifecycle.quarantine(epoch, removed.dbus)
                    with self._persistence_lock:
                        self._write_persistence(self._persistence_file, [*self._razer_devices, removed])
                finally:
                    if epoch is not None:
                        self._lifecycle.release_claim(epoch)
                    self.logger.warning('Removing %s', device.sys_name)
                    self.device_removed()
        finally:
            with self._device_lock:
                self._lifecycle.inflight.pop(done, None)
                done.set()

    def _udev_input_event(self, device):
        """
        Function called by the Udev monitor (#observerPattern)

        :param device: Udev device
        :type device: pyudev.device._device.Device
        """
        self.logger.debug('Device event [%s]: %s', device.action, device.device_path)
        if device.action == 'add':
            epoch = self._lifecycle.observe(device)
            if epoch is None:
                return
            device = DiscoveryEvent(device, epoch)
            with self._udev_collection_lock:
                if self._collecting_udev:
                    self._collecting_udev_devices.append(device)
                    return

                self._collecting_udev_devices = [device]
                self._collecting_udev = True
                t = threading.Thread(target=self._collecting_udev_method, args=(device,))
                with self._device_lock:
                    if self._stopping:
                        self._collecting_udev_devices = []
                        self._collecting_udev = False
                        return
                    self._lifecycle.workers.add(t)
                    try:
                        t.start()
                    except BaseException:
                        self._lifecycle.workers.discard(t)
                        self._collecting_udev_devices = []
                        self._collecting_udev = False
                        raise
        elif device.action == 'remove':
            self._remove_device(device)

    def _collecting_udev_method(self, device):
        self._lifecycle.stop_event.wait(2)  # delay to let udev add all sibling interfaces
        with self._udev_collection_lock:
            devices = self._collecting_udev_devices
            self._collecting_udev_devices = []
            self._collecting_udev = False

        try:
            devices.sort(key=lambda x: x.sys_path, reverse=True)
            for d in devices:
                if self._stopping or not os.path.exists(d.sys_path):
                    continue
                device_match = d.sys_name.split('.')[0]
                additional_interfaces = sorted(alt.sys_path for alt in devices
                                               if device_match in alt.sys_name and alt.sys_name != d.sys_name)
                self._dispatch_device(d, additional_interfaces)
        finally:
            with self._device_lock:
                self._lifecycle.workers.discard(threading.current_thread())

    def _dispatch_device(self, device, additional_interfaces):
        if not isinstance(device, DiscoveryEvent):
            epoch = self._lifecycle.observe(device)
            if epoch is None:
                return
            device = DiscoveryEvent(device, epoch)
        if self._uses_candidate_receiver(device) or self._uses_candidate_dock(device):
            return self._add_device(device, additional_interfaces=additional_interfaces)
        with self._device_lock:
            epoch = device.epoch
            if (not self._lifecycle.current(epoch) or epoch in self._lifecycle.discovery_workers
                    or device.sys_name in self._pending_device_retries or device.sys_name in self._razer_devices):
                return
            worker = threading.Thread(target=self._run_discovery, args=(device, additional_interfaces))
            self._lifecycle.discovery_workers[epoch] = worker
            self._lifecycle.workers.add(worker)
            try:
                worker.start()
            except BaseException:
                del self._lifecycle.discovery_workers[epoch]
                self._lifecycle.workers.discard(worker)
                raise

    def _run_discovery(self, device, additional_interfaces):
        try:
            self._add_device(device, additional_interfaces=additional_interfaces)
        except Exception as err:
            self.logger.warning('Could not discover device %s: %s', device.sys_name, err)
        finally:
            with self._device_lock:
                self._lifecycle.discovery_workers.pop(device.epoch, None)
                self._lifecycle.workers.discard(threading.current_thread())

    def run(self):
        """
        Run the daemon
        """
        self.logger.info('Serving DBus')

        # Start listening for device changes
        self._udev_observer.start()

        # Start the mainloop
        try:
            self._main_loop.run()
        except KeyboardInterrupt:
            self.logger.debug('Shutting down')

    def stop(self):
        """
        Wrapper for quit
        """
        self.quit(None)

    def quit(self, signum):
        """
        Quit by stopping the main loop, observer, and screensaver thread
        """
        # pylint: disable=unused-argument
        if signum is None:
            self.logger.info('Stopping daemon.')
        else:
            self.logger.info('Stopping daemon on signal %d', signum)

        with self._device_lock:
            if self._stopping:
                return
            self._stopping = True
            self._lifecycle.stopping = True
            self._lifecycle.stop_event.set()
            for epoch in self._lifecycle.epochs.values():
                epoch.cancelled.set()
            candidates = getattr(self, '_candidate_receiver_lifecycle', None)
            if candidates is not None:
                candidates.begin_close()
            docks = getattr(self, '_candidate_dock_discovery', None)
            if docks is not None:
                docks.begin_close()
            retries = [pending_retry[1] for pending_retry in self._pending_device_retries.values()]
            self._pending_device_retries.clear()
            workers = set(self._lifecycle.workers) | set(retries)
            inflight = list(self._lifecycle.inflight.values())

        for retry in retries:
            retry.cancel()

        autosave = getattr(self, '_autosave_persistence', None)
        if autosave is not None:
            autosave.close()

        if docks is not None and not docks.close():
            self.logger.warning('Candidate dock shutdown incomplete: resources or requested intent could not drain')
        if candidates is not None and not candidates.close():
            self.logger.warning('Candidate receiver resources remain quarantined at shutdown')

        # Never hold a collection lock across a worker join or in-flight I/O.
        for worker in workers:
            if worker is not threading.current_thread() and worker.ident is not None:
                worker.join()
        for thread, done in inflight:
            if thread is not threading.current_thread():
                done.wait()

        # "Resume" all devices, in case they're still "suspended"
        # (lights off because of screensaver)
        try:
            self.resume_devices()
        except OSError as err:
            self.logger.warning("Could not resume all devices while stopping: %s", err)

        self._main_loop.quit()

        # Stop udev monitor
        self._udev_observer.send_stop()
        if self._udev_observer is not threading.current_thread() and self._udev_observer.ident is not None:
            self._udev_observer.join()

        for device in self._razer_devices:
            release_device(device.dbus, logger=self.logger)
        for epoch, device in list(self._lifecycle.quarantined.items()):
            if candidates is not None and candidates.owns(epoch):
                continue  # Its exact owner retains failed callbacks/claims.
            if docks is not None and docks.owns(epoch):
                continue
            if release_device(device, rollback=True, logger=self.logger):
                with self._device_lock:
                    self._lifecycle.quarantined.pop(epoch, None)
                self._lifecycle.release_claim(epoch)

        # Write config
        self.write_persistence(self._persistence_file)
