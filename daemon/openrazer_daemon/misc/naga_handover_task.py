# SPDX-License-Identifier: GPL-2.0-or-later
"""Single owned operation for the handover candidate.

One operation owns exactly one task. Waiters join via shield only and never
cancel the owned cleanup. Each operation carries its own ticket and stale
flag; a future caller cannot clear them. The first sanitized failure is
cached and replayed on later joins without retrying uncertain work.
"""

import asyncio


class HandoverOperation:
    """Own one transition or close task with a join barrier."""

    def __init__(self, *, ticket, old_lease, target, pinned):
        self.ticket = ticket
        self.old_lease = old_lease
        self.target = target
        self.pinned = pinned
        self.task = None
        self.stale = False
        self.error = None
        self.result = None

    def is_pending(self):
        """Return True while the owned task has not finished."""
        return self.task is not None and not self.task.done()

    def mark_stale(self):
        """Retire this operation's ticket; never touches another operation."""
        self.stale = True

    def set_task(self, task):
        """Retain the owned task reference exactly once."""
        self.task = task

    def set_result(self, result):
        """Cache success; only the owned task calls this."""
        self.result = result

    def set_error(self, error):
        """Cache the first sanitized failure; later joins replay it."""
        if self.error is None:
            self.error = error

    async def join(self):
        """Join without cancelling the owned task; replay cached outcome."""
        task = self.task
        if task is None:
            if self.error is not None:
                raise self.error
            return self.result
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        if self.error is not None:
            raise self.error
        return self.result
