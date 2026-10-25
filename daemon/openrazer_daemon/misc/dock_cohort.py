# SPDX-License-Identifier: GPL-2.0-or-later

"""Explicit, single-owner candidate intent file. Never select a default path.

Load only requested intent, before settings publication. No migration, mkdir,
automatic restore or hardware I/O. The private directory and file/lock ownership
are checked; operations use a pinned directory and reject external replacement.
"""

from concurrent.futures import Future
import errno
import fcntl
import os
from pathlib import Path
import stat
import tempfile
import threading

from openrazer_daemon.misc.device_lifecycle import DiscoveryCancelled
from openrazer_daemon.misc.dock_settings import DockSettingsStore


def validate_path(path):
    if type(path) is not str or not path or not Path(path).is_absolute() or Path(path).name in ('', '.', '..'):
        raise ValueError('Candidate intent requires an explicit absolute file path')


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class DockIntentStorageError(OSError):
    """A file failure is not evidence that the registered mouse changed."""


class _PinnedStore(DockSettingsStore):
    def __init__(self, owner, path):
        super().__init__(path)
        self.owner = owner

    def _read_payload(self):
        return self.owner.read_payload()

    def _check_storage(self):
        try:
            self.owner.check_storage()
        except (OSError, ValueError) as error:
            self._storage_failed(error)

    def _storage_failed(self, error):
        with self._lock:
            self._persisted = 0  # A detected failure invalidates our remembered durability, not hardware observations.
        raise DockIntentStorageError(getattr(error, 'errno', errno.EIO), str(error)) from error

    def _write_payload(self, payload):
        try:
            self.owner.write_payload(payload)
        except (OSError, ValueError) as error:
            self._storage_failed(error)


class DockSettingsCohort:
    def __init__(self, state, path, *, forbidden_paths=()):
        validate_path(path)
        self.state, self.path = state, Path(path)
        self.forbidden_paths = tuple(Path(item) for item in forbidden_paths if item is not None)
        self.store = _PinnedStore(self, path)
        self.ready = Future()
        self.loaded = False
        self._cancelled = threading.Event()
        self._directory = self._lock_file = self._directory_identity = None
        self._expected = None
        self._worker = None
        self._started = self._closed = False

    def start(self):
        with self.state.lock:
            if self._started:
                return self.ready
            self._started = True
            if self._closed or self._cancelled.is_set() or self.state.stopping:
                self.ready.set_exception(DiscoveryCancelled())
                return self.ready

            def run():
                try:
                    if self.ready.set_running_or_notify_cancel():
                        self._prepare()
                        self.ready.set_result(self.store)
                except BaseException as error:
                    self.ready.set_exception(error)
                finally:
                    with self.state.lock:
                        self.state.workers.discard(threading.current_thread())
            try:
                self._worker = threading.Thread(target=run, name='razer-dock-intent-load', daemon=True)
                self.state.workers.add(self._worker)
                self._worker.start()
            except BaseException as error:
                self.state.workers.discard(self._worker)
                self.ready.set_exception(error)
        return self.ready

    def retire(self):
        self._cancelled.set()

    def _checkpoint(self):
        if self._closed or self._cancelled.is_set() or self.state.stopping:
            raise DiscoveryCancelled()

    def _prepare(self):
        self._checkpoint()
        resolved = self.path.resolve()
        if any(resolved == item.resolve() for item in self.forbidden_paths):
            raise ValueError('Candidate intent must not alias legacy configuration or persistence')
        self._directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        info = os.fstat(self._directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError(errno.EACCES, 'Candidate intent directory must be private and owned')
        self._directory_identity = info.st_dev, info.st_ino
        self._check_directory()
        self._lock_file = os.open('.' + self.path.name + '.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600, dir_fd=self._directory)
        self._private_file(os.fstat(self._lock_file))
        fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self._expected = self._target()
        if self._expected is not None:
            self.store.load()
        self._checkpoint()
        self.loaded = True  # Loading never applies any setting or observation.

    @staticmethod
    def _private_file(info):
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise PermissionError(errno.EACCES, 'Candidate state files must be private, owned regular files')

    def _check_directory(self):
        if self._directory is None or self._closed:
            raise OSError(errno.ESTALE, 'Candidate intent directory is not owned')
        info = os.stat(self.path.parent, follow_symlinks=False)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077
                or (info.st_dev, info.st_ino) != self._directory_identity):
            raise OSError(errno.ESTALE, 'Candidate intent directory was replaced')
        if self._lock_file is not None:
            lock = os.stat('.' + self.path.name + '.lock', dir_fd=self._directory, follow_symlinks=False)
            owned = os.fstat(self._lock_file)
            self._private_file(lock)
            if (lock.st_dev, lock.st_ino) != (owned.st_dev, owned.st_ino):
                raise OSError(errno.ESTALE, 'Candidate intent lock was replaced')

    def _target(self):
        try:
            info = os.stat(self.path.name, dir_fd=self._directory, follow_symlinks=False)
        except FileNotFoundError:
            return None
        self._private_file(info)
        for path in self.forbidden_paths:
            try:
                other = os.stat(path)
            except FileNotFoundError:
                continue
            if (info.st_dev, info.st_ino) == (other.st_dev, other.st_ino):
                raise ValueError('Candidate intent aliases legacy state')
        return _stamp(info)

    def read_payload(self):
        self._check_directory()
        descriptor = os.open(self.path.name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._directory)
        try:
            info = os.fstat(descriptor)
            self._private_file(info)
            if _stamp(info) != self._expected:
                raise OSError(errno.ESTALE, 'Candidate intent changed during load')
            with os.fdopen(descriptor, 'rb') as stream:
                descriptor = None
                payload = stream.read(65537)
                if _stamp(os.fstat(stream.fileno())) != self._expected:
                    raise OSError(errno.ESTALE, 'Candidate intent changed during load')
        finally:
            if descriptor is not None:
                os.close(descriptor)
        self._check_directory()
        if self._target() != self._expected:
            raise OSError(errno.ESTALE, 'Candidate intent was replaced during load')
        return payload

    def write_payload(self, payload):
        if not self.loaded:
            raise OSError(errno.EAGAIN, 'Candidate intent load has not succeeded')
        self.check_storage()
        descriptor, path = tempfile.mkstemp(prefix='.' + self.path.name + '.', dir=f'/proc/self/fd/{self._directory}')
        name = Path(path).name
        try:
            try:
                stream = os.fdopen(descriptor, 'wb')
            except BaseException:
                os.close(descriptor)
                raise
            with stream:
                if stream.write(payload) != len(payload):
                    raise OSError(errno.EIO, 'Short candidate intent write')
                stream.flush()
                os.fsync(stream.fileno())
                info = os.fstat(stream.fileno())
                owned = info.st_dev, info.st_ino
            self._check_directory()
            if self._target() != self._expected:
                raise OSError(errno.ESTALE, 'External candidate intent changed before replace')
            os.replace(name, self.path.name, src_dir_fd=self._directory, dst_dir_fd=self._directory)
            replaced = self._target()
            if replaced is None or replaced[:2] != owned:
                raise OSError(errno.ESTALE, 'Candidate intent replacement was not our temporary')
            self._expected = replaced  # Even a later fsync failure does not authorize overwriting a foreign file.
            os.fsync(self._directory)
            self._check_directory()
            if self._target() != self._expected:
                raise OSError(errno.ESTALE, 'Candidate intent changed before durability confirmation')
        finally:
            try:
                os.unlink(name, dir_fd=self._directory)
            except FileNotFoundError:
                pass

    def check_storage(self):
        if not self.loaded:
            raise OSError(errno.EAGAIN, 'Candidate intent load has not succeeded')
        self._check_directory()
        if self._target() != self._expected:
            raise OSError(errno.ESTALE, 'External candidate intent changes must not be overwritten or applied')

    def close(self):
        if self._worker is threading.current_thread():
            raise RuntimeError('Candidate load worker cannot drain itself')
        self.retire()
        if self._worker is not None and self._worker.ident is not None:
            self._worker.join()
        with self.store._file_lock:
            self._closed = True
            for name in ('_lock_file', '_directory'):
                descriptor = getattr(self, name)
                if descriptor is not None:
                    setattr(self, name, None)
                    os.close(descriptor)
