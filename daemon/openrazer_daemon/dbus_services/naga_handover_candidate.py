# SPDX-License-Identifier: GPL-2.0-or-later
import threading
import dbus
import dbus.service
from gi.repository import GLib
from openrazer_daemon.misc.naga_handover_api import ApiError, CONSUMER_NAME, ERROR_PREFIX, INTERFACE, OBJECT_PATH, SERVER_NAME
MAX_INGRESS = 16
DATA_LIMIT = MAX_INGRESS - 1


class NagaHandoverExporter(dbus.service.Object):
    def __init__(self, bus, broker, worker):
        self._bus = bus
        self._broker = broker
        self._worker = worker
        self._guard = threading.Lock()
        self._consumer_owner = None
        self._closing = False
        self._ingress = 0
        self._drained = threading.Event()
        self._drained.set()
        self._close_future = None
        self._close_error = None
        self._close_done = False
        self._match_removed = False
        self._object_removed = False
        self._name_released = False
        try:
            bus.add_signal_receiver(self._on_name_owner_changed, signal_name="NameOwnerChanged", dbus_interface="org.freedesktop.DBus")
        except Exception:
            raise RuntimeError("watch subscription failed")
        try:
            owner = str(bus.get_name_owner(CONSUMER_NAME))
            owner_or_none = owner if owner else None
        except Exception:
            owner_or_none = None
        with self._guard:
            self._consumer_owner = owner_or_none
        try:
            self._broker._reg.set_owner(owner_or_none)
        except Exception:
            pass
        self._bus_name = dbus.service.BusName(SERVER_NAME, bus, do_not_queue=True)
        super().__init__(bus, OBJECT_PATH)

    def _on_name_owner_changed(self, name, old_owner, new_owner):
        try:
            name_s = str(name)
        except Exception:
            return
        try:
            old_s = str(old_owner)
        except Exception:
            old_s = ""
        try:
            new_s = str(new_owner)
        except Exception:
            new_s = ""
        if name_s == CONSUMER_NAME:
            try:
                new_owner_or_none = new_s if new_s else None
            except Exception:
                new_owner_or_none = None
            with self._guard:
                self._consumer_owner = new_owner_or_none
            try:
                self._broker.note_name_owner_changed(name_s, old_s, new_s)
            except Exception:
                pass
            return
        with self._guard:
            active = self._consumer_owner
        if active is None or name_s != active:
            return
        if old_s and not new_s:
            try:
                self._broker.note_peer_disconnect(name_s)
            except Exception:
                pass

    def _is_authorized(self, sender):
        try:
            sender_s = str(sender)
        except Exception:
            return False
        with self._guard:
            if self._closing:
                return False
            owner = self._consumer_owner
        return bool(owner) and sender_s == owner

    def _dbus_error(self, suffix, text):
        exc = dbus.DBusException(text)
        exc._dbus_error_name = ERROR_PREFIX + "." + suffix
        return exc

    def _api_error(self, err):
        base = "InvalidRequest" if err.suffix == "InvalidRequestNoop" else err.suffix
        return self._dbus_error(base, err.text)

    def _dispatch(self, coro, reply, error, is_control=False):
        with self._guard:
            if self._closing:
                try:
                    coro.close()
                except Exception:
                    pass
                error(self._dbus_error("Unavailable", "Service unavailable."))
                return
            limit = MAX_INGRESS if is_control else DATA_LIMIT
            if self._ingress >= limit:
                try:
                    coro.close()
                except Exception:
                    pass
                error(self._dbus_error("Busy", "Handover busy."))
                return
            self._ingress += 1
            if self._ingress > 0:
                try:
                    self._drained.clear()
                except Exception:
                    pass
        try:
            fut = self._worker.submit(coro, is_control=is_control)
        except ApiError as api_err:
            with self._guard:
                self._ingress = max(0, self._ingress - 1)
                if self._ingress == 0:
                    try:
                        self._drained.set()
                    except Exception:
                        pass
            error(self._api_error(api_err))
            return
        except Exception:
            with self._guard:
                self._ingress = max(0, self._ingress - 1)
                if self._ingress == 0:
                    try:
                        self._drained.set()
                    except Exception:
                        pass
            error(self._dbus_error("Unavailable", "Service unavailable."))
            return

        def _done(done):
            def _deliver():
                with self._guard:
                    self._ingress = max(0, self._ingress - 1)
                    if self._ingress == 0:
                        try:
                            self._drained.set()
                        except Exception:
                            pass
                try:
                    cancelled = done.cancelled()
                except Exception:
                    cancelled = False
                if cancelled:
                    try:
                        error(self._dbus_error("Unavailable", "Service unavailable."))
                    except Exception:
                        pass
                    return
                exc = done.exception()
                if exc is not None:
                    if isinstance(exc, ApiError):
                        try:
                            error(self._api_error(exc))
                        except Exception:
                            pass
                    else:
                        try:
                            error(self._dbus_error("Unavailable", "Service unavailable."))
                        except Exception:
                            pass
                    return
                try:
                    result = done.result()
                except ApiError as api_err:
                    captured = self._api_error(api_err)
                    try:
                        error(captured)
                    except Exception:
                        pass
                    return
                except Exception:
                    try:
                        error(self._dbus_error("Unavailable", "Service unavailable."))
                    except Exception:
                        pass
                    return
                try:
                    reply(result)
                except Exception:
                    pass
                return
            GLib.idle_add(_deliver)
        fut.add_done_callback(_done)

    @dbus.service.method(INTERFACE, in_signature="", out_signature="s", async_callbacks=("reply", "error"), sender_keyword="sender")
    def GetSnapshot(self, reply, error, sender=None):
        if not self._is_authorized(sender):
            error(self._dbus_error("Unauthorized", "Unauthorized."))
            return
        self._dispatch(self._broker.get_snapshot(str(sender)), reply, error, is_control=False)

    @dbus.service.method(INTERFACE, in_signature="s", out_signature="s", async_callbacks=("reply", "error"), sender_keyword="sender")
    def Begin(self, payload, reply, error, sender=None):
        if not self._is_authorized(sender):
            error(self._dbus_error("Unauthorized", "Unauthorized."))
            return
        self._dispatch(self._broker.begin(str(sender), str(payload)), reply, error, is_control=False)

    @dbus.service.method(INTERFACE, in_signature="s", out_signature="s", async_callbacks=("reply", "error"), sender_keyword="sender")
    def Complete(self, payload, reply, error, sender=None):
        if not self._is_authorized(sender):
            error(self._dbus_error("Unauthorized", "Unauthorized."))
            return
        self._dispatch(self._broker.complete(str(sender), str(payload)), reply, error, is_control=False)

    @dbus.service.method(INTERFACE, in_signature="s", out_signature="s", async_callbacks=("reply", "error"), sender_keyword="sender")
    def GetOutcome(self, payload, reply, error, sender=None):
        if not self._is_authorized(sender):
            error(self._dbus_error("Unauthorized", "Unauthorized."))
            return
        self._dispatch(self._broker.get_outcome(str(sender), str(payload)), reply, error, is_control=False)

    @dbus.service.method(INTERFACE, in_signature="s", out_signature="s", async_callbacks=("reply", "error"), sender_keyword="sender")
    def Abort(self, payload, reply, error, sender=None):
        if not self._is_authorized(sender):
            error(self._dbus_error("Unauthorized", "Unauthorized."))
            return
        self._dispatch(self._broker.abort(str(sender), str(payload)), reply, error, is_control=True)

    def begin_close(self):
        with self._guard:
            if self._close_future is not None:
                return self._close_future
            self._closing = True
            try:
                old = self._consumer_owner
            except Exception:
                old = None
            try:
                self._consumer_owner = None
            except Exception:
                pass
        try:
            self._broker.note_name_owner_changed(
                CONSUMER_NAME, str(old or ""), "")
        except Exception:
            pass
        try:
            fut = self._worker.submit(self._broker.aclose(), is_control=True)
        except Exception:
            import concurrent.futures as _cf
            with self._guard:
                if self._close_error is None:
                    self._close_error = RuntimeError("close join failed")
                err = self._close_error
            failed = _cf.Future()
            try:
                failed.set_exception(err)
            except Exception:
                pass
            with self._guard:
                self._close_future = failed
            return failed
        with self._guard:
            self._close_future = fut
        return fut

    async def _wait_drained_async(self, timeout):
        import asyncio as _aio
        import time as _time
        deadline = _time.monotonic() + timeout
        while True:
            with self._guard:
                ing = self._ingress
            if ing <= 0:
                return True
            if _time.monotonic() >= deadline:
                return False
            try:
                await _aio.sleep(0.02)
            except _aio.CancelledError:
                raise

    def _do_native_cleanup(self):
        first = None
        with self._guard:
            need_match = not self._match_removed
        if need_match:
            try:
                self._bus.remove_signal_receiver(
                    self._on_name_owner_changed,
                    signal_name="NameOwnerChanged",
                    dbus_interface="org.freedesktop.DBus")
            except Exception:
                if first is None:
                    first = RuntimeError("close join failed")
            else:
                with self._guard:
                    self._match_removed = True
        with self._guard:
            need_obj = not self._object_removed
        if need_obj:
            try:
                self.remove_from_connection()
            except Exception:
                if first is None:
                    first = RuntimeError("close join failed")
            else:
                with self._guard:
                    self._object_removed = True
        with self._guard:
            need_name = not self._name_released
        if need_name:
            try:
                self._bus.release_name(SERVER_NAME)
            except Exception:
                if first is None:
                    first = RuntimeError("close join failed")
            else:
                with self._guard:
                    self._name_released = True
                try:
                    with self._guard:
                        self._bus_name = None
                except Exception:
                    pass
        return first

    async def aclose(self, timeout=15):
        import asyncio as _aio
        import concurrent.futures as _cf
        try:
            fut = self.begin_close()
        except Exception:
            with self._guard:
                if self._close_error is None:
                    self._close_error = RuntimeError("close join failed")
                err = self._close_error
            raise err from None
        with self._guard:
            if self._close_done and self._close_error is not None:
                raise self._close_error from None
        broker_fixed = None
        try:
            try:
                loop = _aio.get_running_loop()
            except Exception:
                loop = None
            if loop is not None:
                await _aio.wait_for(
                    _aio.shield(_aio.wrap_future(fut)), timeout)
            else:
                fut.result(timeout=timeout)
        except (_aio.TimeoutError, TimeoutError, _cf.TimeoutError):
            raise RuntimeError("close pending") from None
        except _aio.CancelledError:
            raise
        except Exception:
            with self._guard:
                if self._close_error is None:
                    self._close_error = RuntimeError("close join failed")
                broker_fixed = self._close_error
        try:
            drained_ok = await self._wait_drained_async(timeout)
        except _aio.CancelledError:
            raise
        if not drained_ok:
            raise RuntimeError("close pending") from None
        with self._guard:
            if self._close_done:
                if self._close_error is not None:
                    raise self._close_error from None
                if broker_fixed is not None:
                    raise broker_fixed from None
                return None
        native_first = self._do_native_cleanup()
        with self._guard:
            if broker_fixed is not None:
                if self._close_error is None:
                    self._close_error = broker_fixed
            elif native_first is not None:
                if self._close_error is None:
                    self._close_error = native_first
            self._close_done = True
            if self._close_error is not None:
                raise self._close_error from None
        return None

    def close(self):
        return self.begin_close()
