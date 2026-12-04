# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import threading
from gi.repository import GLib
MAX_INGRESS = 16
DATA_LIMIT = MAX_INGRESS - 1


class WorkerHost:
    def __init__(self, max_pending=16):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._futures = set()
        self._guard = threading.Lock()
        self._started = False
        self._max = max_pending
        self._closing = False
        self._closed = False

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(self):
        if not self._started:
            self._started = True
            self._thread.start()

    def pending_count(self):
        with self._guard:
            return len([f for f in self._futures if not f.done()])

    def submit(self, coro, is_control=False):
        from openrazer_daemon.misc.naga_handover_api import ApiError
        with self._guard:
            if not self._started or self._closed:
                try:
                    coro.close()
                except Exception:
                    pass
                raise ApiError("Unavailable")
            if self._closing and not is_control:
                try:
                    coro.close()
                except Exception:
                    pass
                raise ApiError("Unavailable")
            active = len([f for f in self._futures if not f.done()])
            limit = self._max if is_control else max(0, self._max - 1)
            if active >= limit:
                try:
                    coro.close()
                except Exception:
                    pass
                raise ApiError("Busy")
            try:
                fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
            except Exception:
                try:
                    coro.close()
                except Exception:
                    pass
                raise
            self._futures.add(fut)

        def _drop(done):
            with self._guard:
                self._futures.discard(done)
            try:
                if not done.cancelled():
                    done.exception()
            except Exception:
                pass
        fut.add_done_callback(_drop)
        return fut

    def _snapshot_tasks_blocking(self, timeout=2.0):
        if not self._started:
            return []
        try:
            wloop = self._loop
        except Exception:
            return []
        try:
            if wloop.is_closed():
                return []
        except Exception:
            pass

        async def _collect():
            try:
                cur = asyncio.current_task()
            except Exception:
                cur = None
            try:
                tasks = asyncio.all_tasks()
            except Exception:
                return []
            out = []
            for t in list(tasks):
                try:
                    if t is cur:
                        continue
                    if t.done():
                        try:
                            if not t.cancelled():
                                t.exception()
                        except Exception:
                            pass
                        continue
                    out.append(t)
                except Exception:
                    continue
            return out

        try:
            cf = asyncio.run_coroutine_threadsafe(_collect(), wloop)
        except Exception:
            try:
                if wloop.is_closed():
                    return []
            except Exception:
                pass
            return None
        try:
            return cf.result(timeout=timeout)
        except Exception:
            try:
                if wloop.is_closed():
                    return []
            except Exception:
                pass
            return None

    async def _snapshot_tasks_async(self, timeout=2.0):
        if not self._started:
            return []
        try:
            wloop = self._loop
        except Exception:
            return []
        try:
            if wloop.is_closed():
                return []
        except Exception:
            pass

        async def _collect():
            try:
                cur = asyncio.current_task()
            except Exception:
                cur = None
            try:
                tasks = asyncio.all_tasks()
            except Exception:
                return []
            out = []
            for t in list(tasks):
                try:
                    if t is cur:
                        continue
                    if t.done():
                        try:
                            if not t.cancelled():
                                t.exception()
                        except Exception:
                            pass
                        continue
                    out.append(t)
                except Exception:
                    continue
            return out

        try:
            caller = asyncio.get_running_loop()
        except Exception:
            caller = None
        if caller is None or caller is wloop:
            # Fall back to blocking query without deadlock when on worker loop.
            # Run in a helper thread to avoid blocking the worker loop itself.
            import concurrent.futures as _cf

            def _blocking():
                try:
                    cf = asyncio.run_coroutine_threadsafe(_collect(), wloop)
                    return cf.result(timeout=timeout)
                except Exception:
                    return None

            if caller is wloop:
                return None
            try:
                res = await caller.run_in_executor(None, _blocking)
                return res
            except Exception:
                return None
        try:
            cf = asyncio.run_coroutine_threadsafe(_collect(), wloop)
        except Exception:
            return None
        try:
            wrapped = asyncio.wrap_future(cf)
        except Exception:
            return None
        try:
            res = await asyncio.wait_for(asyncio.shield(wrapped), timeout)
            return res
        except (asyncio.TimeoutError, TimeoutError):
            return None
        except asyncio.CancelledError:
            raise
        except Exception:
            return None

    def stop(self):
        import threading as _th
        if _th.current_thread() is self._thread:
            raise RuntimeError("pending owned tasks")
        with self._guard:
            if self._closed:
                return
            self._closing = True
            pending_f = [f for f in self._futures if not f.done()]
            if pending_f:
                raise RuntimeError("pending owned tasks")
        tasks = self._snapshot_tasks_blocking(timeout=2.0)
        if tasks is None or len(tasks) > 0:
            raise RuntimeError("pending owned tasks")
        with self._guard:
            if self._closed:
                return
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        if self._started:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                raise RuntimeError("pending owned tasks")
        try:
            self._loop.close()
        except Exception:
            pass
        with self._guard:
            self._closed = True

    async def ajoin(self, timeout=10):
        import time as _time
        deadline = _time.monotonic() + timeout
        while True:
            with self._guard:
                futures = [f for f in self._futures if not f.done()]
            try:
                tasks = await self._snapshot_tasks_async(timeout=1.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                tasks = None
            if not futures and tasks is not None and len(tasks) == 0:
                return True
            if _time.monotonic() >= deadline:
                return False
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                raise

    async def ajoin_then_stop(self, timeout=10):
        import threading as _th
        import time as _time
        try:
            caller = asyncio.get_running_loop()
        except Exception:
            caller = None
        if caller is not None and caller is self._loop:
            raise RuntimeError("pending owned tasks")
        if _th.current_thread() is self._thread:
            raise RuntimeError("pending owned tasks")
        with self._guard:
            if self._closed:
                return
            self._closing = True
        deadline = _time.monotonic() + timeout
        while True:
            with self._guard:
                futures = [f for f in self._futures if not f.done()]
            try:
                tasks = await self._snapshot_tasks_async(timeout=1.0)
            except asyncio.CancelledError:
                raise
            except Exception:
                tasks = None
            if not futures and tasks is not None and len(tasks) == 0:
                break
            if _time.monotonic() >= deadline:
                raise RuntimeError("pending owned tasks")
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                raise
        with self._guard:
            if self._closed:
                return
            self._closed = True
        with self._guard:
            futures2 = [f for f in self._futures if not f.done()]
        try:
            tasks2 = await self._snapshot_tasks_async(timeout=1.0)
        except asyncio.CancelledError:
            with self._guard:
                self._closed = False
            raise
        except Exception:
            tasks2 = None
        if futures2 or tasks2 is None or len(tasks2) > 0:
            with self._guard:
                self._closed = False
            raise RuntimeError("pending owned tasks")
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        try:
            if caller is not None:
                await caller.run_in_executor(None, lambda: self._thread.join(timeout=timeout))
            elif self._started:
                self._thread.join(timeout=timeout)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        if self._thread.is_alive():
            with self._guard:
                self._closed = False
            raise RuntimeError("pending owned tasks")
        try:
            self._loop.close()
        except Exception:
            pass

    def join(self, timeout=10):
        import concurrent.futures as _cf
        with self._guard:
            pending = [f for f in self._futures if not f.done()]
        if not pending:
            tasks = self._snapshot_tasks_blocking(timeout=1.0)
            return tasks is not None and len(tasks) == 0
        _, not_done = _cf.wait(pending, timeout=timeout)
        if len(not_done) > 0:
            return False
        tasks = self._snapshot_tasks_blocking(timeout=1.0)
        if tasks is None:
            return False
        return len(tasks) == 0


class GlibRunner:
    def __init__(self):
        self._loop = GLib.MainLoop()
        self._thread = threading.Thread(target=self._loop.run, daemon=True)
        self._started = False

    def start(self):
        if not self._started:
            self._started = True
            self._thread.start()

    def quit(self):
        try:
            self._loop.quit()
        except Exception:
            pass

    def join(self, timeout=10):
        if self._started:
            self._thread.join(timeout=timeout)
            return not self._thread.is_alive()
        return True

    @staticmethod
    def idle(call, *args):
        GLib.idle_add(call, *args)
