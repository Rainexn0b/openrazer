# SPDX-License-Identifier: GPL-2.0-or-later

"""One-admission async initial pairing. Stop/cancel never promise RF rollback.

No external callback runs under the owner lock (collection -> owner is the only
permitted order). The supplied operation context retains the parent through all
pre-registered Future callbacks. RPC export/reply ownership is a separate gate.
Completion commits under the lock before delivering outside it: cancellation
after that point returns the committed observation, not a false abort claim.
Admitted Futures are noncancellable; only the explicit cancel method fences work.
"""

from concurrent.futures import Future
from dataclasses import dataclass, field, replace
import threading
import time

from openrazer_daemon.misc.dock_pairing_types import MAX_TOKEN, KernelPairingState, PairingError, PairingSnapshot, positive


@dataclass(eq=False)
class _Job:
    kind: str
    expected: object
    known_verified: bool = False
    future: Future = field(default_factory=Future)
    cancel: threading.Event = field(default_factory=threading.Event)
    committed: bool = False


class DockPairing:
    def __init__(self, control, operation, safe_topology, *, clock=time.monotonic, wait=None):
        if not callable(operation) or not callable(safe_topology):
            raise ValueError('Pairing needs mandatory parent admission and physical topology gates')
        self.control, self._operation, self._safe_topology = control, operation, safe_topology
        self._clock, self._wait = clock, wait or (lambda event, seconds: event.wait(seconds))
        self._lock = threading.RLock()
        self._close_lock = threading.Lock()
        self._snapshot = PairingSnapshot(control.parent.generation)
        self._kernel = self._selected = None
        self._worker = self._job = None
        self._workers = []
        self._needs_reconcile = False
        self._retired = self._closed = self._start_uncertain = False
        self._close_error = None

    def snapshot(self):
        with self._lock:
            return self._snapshot

    def _expect(self, generation, operation):
        if not positive(generation) or type(operation) is not int or not 0 <= operation < MAX_TOKEN:
            raise PairingError('InvalidArgument')
        if self._retired or generation != self._snapshot.generation or operation != self._snapshot.operation:
            raise PairingError('StaleRegistration')

    def _current(self, cancel):
        with self._lock:
            if self._retired or cancel.is_set():
                raise PairingError('Uncertain')
        self.control.check()  # May take the collection lock; never under ours.

    def _publish(self, kernel, phase=None):
        self._kernel = kernel
        phase = phase or kernel.phase
        self._snapshot = replace(self._snapshot, phase=phase, candidates=kernel.candidates if phase == 'results' else (),
                                 identity_generation=kernel.identity_generation if phase == 'verified' else 0,
                                 serial=kernel.serial if phase == 'verified' else '')

    def _clear(self, phase):
        self._selected = None
        self._snapshot = replace(self._snapshot, phase=phase, candidates=(), identity_generation=0, serial='')

    def refresh(self, generation, operation):
        return self._submit(generation, operation, 'refresh')

    def scan(self, generation, operation, interruption_ack):
        if interruption_ack is not True:
            raise PairingError('InvalidArgument')
        return self._submit(generation, operation, 'scan')

    def pair(self, generation, operation, pid, isolated):
        if type(pid) is not int or pid != 0xe8 or isolated is not True:
            raise PairingError('InvalidArgument')
        return self._submit(generation, operation, 'pair')

    def reconcile(self, generation, operation):
        return self._submit(generation, operation, 'reconcile')

    def _scan(self, expected, cancel):
        deadline = self._clock() + 15
        result = self.control.scan(expected)
        for _ in range(150):
            self._current(cancel)
            if self._clock() >= deadline:
                break
            if result.phase == 'results':
                return result
            self._wait(cancel, 0.1)
            self._current(cancel)
            if self._clock() >= deadline:
                break
            result = self.control.poll_scan(result)  # Cached-only, never RF polling.
        raise PairingError('Uncertain')

    @staticmethod
    def _same_instance(expected, result):
        if not isinstance(result, KernelPairingState):
            raise PairingError('Unavailable')
        if expected is not None and result.instance != expected.instance:
            raise PairingError('StaleRegistration')

    def _perform(self, job):
        self._current(job.cancel)
        if job.kind != 'refresh':
            if self._safe_topology() is not True:
                raise PairingError('Conflict')
            self._current(job.cancel)
        if job.kind == 'refresh':
            result = self.control.state()
        elif job.kind == 'scan':
            result = self._scan(job.expected, job.cancel)
        elif job.kind == 'pair':
            result = self.control.pair(job.expected, 0xe8, True)
        else:
            # Only this explicit request may recover the token after an unknown
            # write outcome. No automatic follow-up query runs on error/cancel.
            current = self.control.state()
            self._same_instance(job.expected, current)
            self._current(job.cancel)
            result = self.control.reconcile(current)
        self._same_instance(job.expected, result)
        if job.kind != 'refresh':
            try:
                if self._safe_topology() is not True:
                    raise PairingError('Uncertain')
            except BaseException:
                raise PairingError('Uncertain') from None
        self._current(job.cancel)
        return result

    def _complete(self, job, result=None, error=None):
        with self._lock:
            if job.committed:
                return
            job.committed = True
            if (self._retired or job.cancel.is_set()) and not self._start_uncertain:
                error = PairingError('Uncertain')
            if error is not None:
                error = error if isinstance(error, PairingError) else PairingError('Unavailable')
                self._needs_reconcile = True
                if not self._retired:
                    self._clear('uncertain')
            else:
                if job.kind == 'refresh':
                    known_verified = job.known_verified and job.expected == result
                    if (result.phase != 'idle' and not known_verified) or (self._kernel is not None and self._kernel.token != result.token):
                        self._needs_reconcile = True
                else:
                    self._needs_reconcile = False
                self._publish(result, 'uncertain' if self._needs_reconcile else None)
                self._selected = result if job.kind == 'scan' and result.phase == 'results' else None
            observation = self._snapshot
        try:
            if not job.future.cancelled():
                if error is None:
                    job.future.set_result(observation)
                else:
                    job.future.set_exception(error)
        except BaseException:
            self._retain_failure()  # A callback must not escape a native thread.

    def _retain_failure(self):
        with self._lock:
            self._close_error = self._close_error or PairingError('Unavailable')
            self._retired = True
            self._clear('unavailable')
        self.control.retire()

    def _run(self, job):
        try:
            with self._lock:
                if job.committed:
                    return  # A late native entry after an uncertain start.
            with self._operation():
                try:
                    result = self._perform(job)
                except BaseException as error:
                    self._complete(job, error=error)
                else:
                    self._complete(job, result=result)
        except BaseException as error:
            if job.committed:
                self._retain_failure()  # Failed context exit after reply delivery.
            else:
                self._complete(job, error=error)
        finally:
            with self._lock:
                if self._job is job and not self._start_uncertain:
                    self._job = None
                    self._snapshot = replace(self._snapshot, busy=False)

    def _submit(self, generation, operation, kind):
        launch_error = None
        with self._lock:
            self._expect(generation, operation)
            if self._job is not None:
                raise PairingError('Busy')
            if self._snapshot.operation >= MAX_TOKEN - 1:
                raise PairingError('Unavailable')
            if kind != 'refresh' and self._kernel is None:
                raise PairingError('NotReady')
            if kind == 'scan' and self._snapshot.phase != 'idle':
                raise PairingError('NotReady')
            if kind == 'pair' and (self._selected is None or self._snapshot.phase != 'results' or self._snapshot.candidates != (0xe8,)):
                raise PairingError('NotReady')
            job = _Job(kind, self._selected if kind == 'pair' else self._kernel, self._snapshot.phase == 'verified')
            # Ownership begins at admission, not native-thread entry. A caller
            # must not cancel this Future and invoke its callbacks on an unowned
            # thread. Explicit cancel retains this job through worker completion.
            job.future.set_running_or_notify_cancel()
            self._job = job
            self._snapshot = replace(self._snapshot, operation=operation + 1, busy=True,
                                     phase={'scan': 'scanning', 'pair': 'pairing', 'reconcile': 'reconciling', 'refresh': 'refreshing'}[kind],
                                     candidates=(), identity_generation=0, serial='')
            try:
                self._worker = threading.Thread(target=lambda: self._run(job), name='razer-dock-pairing')
            except BaseException:
                self._retired = True
                self._job = None
                self._snapshot = replace(self._snapshot, phase='unavailable', busy=False)
                launch_error = PairingError('Unavailable')
            else:
                self._workers = [worker for worker in self._workers if worker.is_alive()] + [self._worker]
                try:
                    self._worker.start()
                except BaseException:
                    self._start_uncertain = self._retired = True
                    job.cancel.set()
                    self._clear('unavailable')
                    launch_error = self._close_error = PairingError('Unavailable')
        if launch_error is not None:
            self.control.retire()
            self._complete(job, error=launch_error)
            raise launch_error from None
        return job.future

    def cancel(self, generation, operation):
        with self._lock:
            self._expect(generation, operation)
            if self._job is not None:
                if self._job.committed:
                    return self._snapshot  # Completion won; do not claim abort.
                self._job.cancel.set()
            self._needs_reconcile = True
            self._clear('uncertain')
            return self._snapshot

    def retire(self):
        with self._lock:
            self._retired = True
            if self._job is not None:
                self._job.cancel.set()
            self._clear('unavailable')
        self.control.retire()

    def close(self):
        with self._lock:
            if threading.current_thread() in self._workers:
                raise RuntimeError('Pairing worker/callback cannot drain itself')
        self.retire()
        with self._close_lock:
            try:
                for worker in self._workers:
                    if worker.ident is not None:
                        worker.join()
            except BaseException:
                self._close_error = self._close_error or PairingError('Unavailable')
                raise self._close_error from None
            if self._close_error is not None:
                raise self._close_error
            if self._closed:
                return
            try:
                self.control.close()
            except BaseException:
                self._close_error = PairingError('Unavailable')
                raise self._close_error from None
            self._closed = True
