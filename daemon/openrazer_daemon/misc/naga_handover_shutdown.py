# SPDX-License-Identifier: GPL-2.0-or-later
import asyncio
import inspect


class ShutdownOwner:
    def __init__(self):
        self._task = None
        self._error = None
        self._done = False
        self._closing = False

    def is_closing(self):
        return self._closing

    def begin(self):
        self._closing = True

    def get_task(self):
        return self._task

    def set_task(self, task):
        if self._task is None:
            self._task = task

    def is_done(self):
        return self._done and (self._task is None or self._task.done())

    def cached_error(self):
        return self._error

    def mark_done(self, error=None):
        self._done = True
        self._error = error

    async def join_owned(self, task, timeout=5):
        if task is None:
            return True
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            return True
        except (asyncio.TimeoutError, TimeoutError):
            return False
        except asyncio.CancelledError:
            try:
                await asyncio.shield(task)
            except BaseException:
                pass
            return True
        except BaseException:
            try:
                if not task.done():
                    await asyncio.shield(task)
            except BaseException:
                pass
            return True


def _fail_closed(broker, inner, fixed=None):
    from openrazer_daemon.misc.naga_handover_api import ApiError
    if fixed is None:
        try:
            fixed = ApiError("Unavailable")
        except Exception:
            fixed = None
    try:
        broker._shutdown.mark_done(fixed)
    except Exception:
        pass
    try:
        broker._reg.set_quarantined()
    except Exception:
        pass
    if inner is not None:
        try:
            inner.quarantine()
        except Exception:
            pass


async def run_shutdown(broker):
    from openrazer_daemon.misc.naga_handover_api import ApiError
    from openrazer_daemon.misc.naga_handover_ports import HandoverStale
    try:
        try:
            broker._candidate.invalidate()
        except Exception:
            pass
        try:
            broker._remote.fail_gate(HandoverStale("stale handover"))
        except Exception:
            pass
        inner = None
        pin_inc = None
        pin_rev = None
        pin_claim = None
        primary = None
        try:
            inner = broker._guarded._inner
            pin_snap = inner.verified_snapshot()
            pin_inc = pin_snap.incarnation
            pin_rev = pin_snap.revision
            pin_claim = pin_snap.claim
        except Exception:
            try:
                primary = ApiError("Unavailable")
            except Exception:
                primary = None
        pending = broker._pending
        fin = pending.get("finalizer") if pending is not None else None
        core = pending.get("task") if pending is not None else None
        rev = broker._revoke_task
        targets = []
        if fin is not None:
            targets.append(fin)
        elif core is not None:
            targets.append(core)
        if rev is not None and not rev.done():
            targets.append(rev)
        for t in targets:
            try:
                await asyncio.shield(t)
            except BaseException:
                pass
        if broker._pending is not None:
            still = broker._pending
            f2 = still.get("finalizer")
            if f2 is not None and not f2.done():
                try:
                    await asyncio.shield(f2)
                except BaseException:
                    pass
            if broker._pending is not None:
                f3 = broker._pending.get("finalizer")
                if f3 is not None and not f3.done():
                    _fail_closed(broker, inner, primary)
                    return
                if f3 is None:
                    try:
                        core_done = still.get("task").done() if still.get("task") is not None else True
                    except Exception:
                        core_done = True
                    if core_done:
                        broker._pending = None
                        try:
                            broker._reg.clear_active_cap()
                        except Exception:
                            pass
                    else:
                        _fail_closed(broker, inner, primary)
                        return
        if primary is not None or inner is None or pin_inc is None:
            _fail_closed(broker, inner, primary)
            return
        try:
            snap_a = inner.verified_snapshot()
        except Exception:
            _fail_closed(broker, inner)
            return
        if snap_a.incarnation is not pin_inc or snap_a.revision != pin_rev:
            _fail_closed(broker, inner)
            return
        try:
            rev2 = broker._revoke_task
        except Exception:
            rev2 = None
        if rev2 is not None:
            try:
                if not rev2.done():
                    try:
                        await asyncio.shield(rev2)
                    except BaseException:
                        pass
            except Exception:
                pass
        try:
            inner.fence()
        except Exception:
            _fail_closed(broker, inner)
            return
        try:
            await inner.drain()
        except BaseException:
            _fail_closed(broker, inner)
            return
        try:
            snap_b = inner.verified_snapshot()
        except Exception:
            _fail_closed(broker, inner)
            return
        if snap_b.incarnation is not pin_inc or snap_b.revision != pin_rev:
            _fail_closed(broker, inner)
            return
        try:
            release_fn = inner.release_owned_resources
            verify_fn = inner.verify_release
            version_fn = inner.current_release_version
        except Exception:
            _fail_closed(broker, inner)
            return
        if not callable(release_fn) or not callable(verify_fn) or not callable(version_fn):
            _fail_closed(broker, inner)
            return
        from openrazer_daemon.misc.naga_handover_release import check_release_proof
        from openrazer_daemon.misc.naga_handover_release import is_native_version
        from openrazer_daemon.misc.naga_handover_release import mint_release_nonce
        try:
            cur = broker._candidate.current_lease
        except Exception:
            cur = None
        retire_error = None
        if cur is not None:
            try:
                broker._guarded.retire_unpublish(cur)
            except Exception as err:
                try:
                    is_stale = isinstance(err, HandoverStale)
                except Exception:
                    is_stale = False
                if is_stale:
                    try:
                        proven_none = inner.published is None
                    except Exception:
                        proven_none = False
                    retire_error = None if proven_none else err
                else:
                    retire_error = err
        nonce = mint_release_nonce()
        proof = None
        release_error = None
        try:
            res = release_fn(nonce)
            if inspect.isawaitable(res):
                proof = await res
            else:
                proof = res
        except BaseException as err:
            release_error = err
            proof = None
        try:
            await broker._candidate.join()
        except BaseException:
            pass
        try:
            snap_f = inner.verified_snapshot()
            ver_f = version_fn()
        except Exception:
            _fail_closed(broker, inner)
            return
        if snap_f.incarnation is not pin_inc or snap_f.revision != pin_rev:
            _fail_closed(broker, inner)
            return
        if not is_native_version(ver_f):
            _fail_closed(broker, inner)
            return
        valid = False
        try:
            valid = bool(check_release_proof(proof, issuer=inner, incarnation=pin_inc,
                                             nonce=nonce, generation=ver_f))
        except Exception:
            valid = False
        if retire_error is not None or release_error is not None or not valid:
            _fail_closed(broker, inner)
            return
        try:
            vres = verify_fn(proof)
        except BaseException:
            _fail_closed(broker, inner)
            return
        if inspect.isawaitable(vres):
            try:
                if inspect.iscoroutine(vres):
                    vres.close()
            except Exception:
                pass
            _fail_closed(broker, inner)
            return
        if vres is not None:
            _fail_closed(broker, inner)
            return
        try:
            snap_g = inner.verified_snapshot()
            ver_g = version_fn()
        except Exception:
            _fail_closed(broker, inner)
            return
        if snap_g.incarnation is not pin_inc or snap_g.revision != pin_rev:
            _fail_closed(broker, inner)
            return
        if snap_g.published is not None or snap_g.claim != pin_claim:
            _fail_closed(broker, inner)
            return
        if not is_native_version(ver_g) or ver_g != ver_f:
            _fail_closed(broker, inner)
            return
        try:
            broker._candidate._current = None
        except Exception:
            pass
        try:
            broker._reg.set_quarantined()
        except Exception:
            pass
        try:
            inner.quarantine()
        except Exception:
            pass
        broker._shutdown.mark_done(None)
        return
    except BaseException:
        try:
            fixed = ApiError("Unavailable")
        except Exception:
            fixed = None
        try:
            broker._shutdown.mark_done(fixed)
        except Exception:
            pass
        return
