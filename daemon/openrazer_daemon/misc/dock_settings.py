# SPDX-License-Identifier: GPL-2.0-or-later

"""Requested intent is durable; observations are exact-registration, memory-only.

Construction and all bookkeeping are I/O-free. Explicit load/flush run on owned
workers or an external startup/shutdown thread, never under collection locks.
One daemon owns a store/path. The file is a separate candidate intent schema,
not a replacement for or an overlay onto legacy direct-device persistence.
"""

from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from openrazer_daemon.misc.dock_transport import DockSetting, validate_values


_MAX_BYTES = 65536
_MAX_REQUESTS = 512


@dataclass(frozen=True, eq=False)
class SettingIntent:
    serial: str
    setting: DockSetting
    values: tuple
    revision: int


@dataclass(frozen=True)
class SettingSnapshot:
    requested: object
    revision: object
    observed: object
    observation_status: str
    pending: bool
    requested_persisted: bool


@dataclass(frozen=True)
class _Observation:
    identity: object
    values: object
    status: str
    applied: object = None
    announced: bool = False


def _serial(serial):
    if type(serial) is not str or not re.fullmatch(r'[A-Z0-9]{1,22}', serial, re.ASCII):
        raise ValueError('Invalid requested mouse serial')


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate intent-file key')
        result[key] = value
    return result


class DockSettingsStore:
    def __init__(self, path=None):
        self._path = None if path is None else Path(path)
        self._lock = threading.RLock()
        self._file_lock = threading.Lock()
        self._intents = {}
        self._observations = {}
        self._revision = self._persisted = 0

    @property
    def path(self):
        return self._path

    def request(self, serial, setting, values):
        _serial(serial)
        validate_values(setting, values)
        with self._lock:
            key = (serial, setting)
            if key not in self._intents and len(self._intents) == _MAX_REQUESTS:
                raise ValueError('Too many requested settings')
            self._revision += 1
            intent = SettingIntent(serial, setting, values, self._revision)
            self._intents[key] = intent
            return intent

    def requested(self, serial, setting):
        _serial(serial)
        if not isinstance(setting, DockSetting):
            raise ValueError('Unknown requested setting')
        with self._lock:
            return self._intents.get((serial, setting))

    def current(self, intent):
        with self._lock:
            return isinstance(intent, SettingIntent) and self._intents.get((intent.serial, intent.setting)) is intent

    def invalidate(self, identity):
        with self._lock:
            self._observations = {key: value for key, value in self._observations.items() if value.identity is not identity}

    def unconfirmed(self, identity, setting):
        with self._lock:
            self._observations[(identity.serial, setting)] = _Observation(identity, None, 'unconfirmed')

    def observe(self, identity, setting, values, *, announced=False):
        validate_values(setting, values)
        if setting is DockSetting.LIGHTING:
            raise ValueError('Lighting has no validated observation getter')
        with self._lock:
            key = (identity.serial, setting)
            old = self._observations.get(key)
            intent = self._intents.get(key)
            if (old is not None and old.identity is identity and old.status == 'confirmed'
                    and old.values == values and old.applied is intent):
                return
            self._observations[key] = _Observation(identity, values, 'observed', announced=announced)

    def forget_announced_dpi(self, identity):
        with self._lock:
            key = (identity.serial, DockSetting.DPI)
            old = self._observations.get(key)
            if old is not None and old.identity is identity and old.announced:
                del self._observations[key]

    def confirm(self, identity, intent):
        with self._lock:
            if not self.current(intent) or identity.serial != intent.serial:
                raise OSError(errno.ESTALE, 'Requested intent was superseded')
            lighting = intent.setting is DockSetting.LIGHTING
            self._observations[(intent.serial, intent.setting)] = _Observation(
                identity, None if lighting else intent.values, 'acknowledged' if lighting else 'confirmed', intent)

    def snapshot(self, identity, setting):
        with self._lock:
            intent = self.requested(identity.serial, setting)
            observation = self._observations.get((identity.serial, setting))
            if observation is not None and observation.identity is not identity:
                observation = None
            return SettingSnapshot(
                None if intent is None else intent.values, None if intent is None else intent.revision,
                None if observation is None else observation.values, 'unknown' if observation is None else observation.status,
                intent is not None and (observation is None or observation.applied is not intent),
                self.path is not None and intent is not None and intent.revision <= self._persisted)

    def load(self):
        if self.path is None:
            return
        with self._file_lock:
            payload = self._read_payload()
            if len(payload) > _MAX_BYTES:
                raise ValueError('Intent file is too large')
            document = json.loads(payload, object_pairs_hook=_object)
            if (type(document) is not dict or set(document) != {'schema_version', 'requests'}
                    or type(document['schema_version']) is not int or document['schema_version'] != 1
                    or type(document['requests']) is not list or len(document['requests']) > _MAX_REQUESTS):
                raise ValueError('Invalid intent file schema')
            decoded = {}
            for entry in document['requests']:
                if type(entry) is not dict or set(entry) != {'serial', 'setting', 'values'} or type(entry['values']) is not list:
                    raise ValueError('Invalid requested setting entry')
                serial, setting, values = entry['serial'], DockSetting(entry['setting']), tuple(entry['values'])
                _serial(serial)
                validate_values(setting, values)
                if (serial, setting) in decoded:
                    raise ValueError('Duplicate requested setting entry')
                decoded[(serial, setting)] = values
            with self._lock:
                if self._revision or self._intents:
                    raise OSError(errno.EBUSY, 'Loading cannot overwrite live application intent')
                for (serial, setting), values in decoded.items():
                    self.request(serial, setting, values)
                self._persisted = self._revision

    def flush(self):
        if self.path is None:
            return  # Memory-only stores never claim durable requested state.
        with self._file_lock:
            self._check_storage()
            with self._lock:
                if self._persisted == self._revision:
                    return
                revision = self._revision
                document = {'schema_version': 1, 'requests': [
                    {'serial': intent.serial, 'setting': intent.setting.value, 'values': list(intent.values)}
                    for _, intent in sorted(self._intents.items(), key=lambda item: (item[0][0], item[0][1].value))]}
            payload = (json.dumps(document, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
            if len(payload) > _MAX_BYTES:
                raise ValueError('Requested intent cannot fit the bounded file schema')
            self._write_payload(payload)
            with self._lock:
                self._persisted = revision

    def _read_payload(self):
        with self.path.open('rb') as stream:
            return stream.read(_MAX_BYTES + 1)

    def _check_storage(self):
        """Optional owned-file validation, including a no-change flush/restore."""

    def _write_payload(self, payload):
        descriptor, name = tempfile.mkstemp(prefix='.' + self.path.name + '.', dir=self.path.parent)
        try:
            try:
                stream = os.fdopen(descriptor, 'wb')
            except BaseException:
                os.close(descriptor)
                raise
            with stream:
                if stream.write(payload) != len(payload):
                    raise OSError(errno.EIO, 'Short requested-intent file write')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)
