"""In-process fan-out of live review events to SSE subscribers.

A review runs in a background task that is independent of any HTTP connection, so a
browser that disconnects does not cancel (or waste) a paid review. Subscribers first get
the run's history, then live events. Copying the history and registering the queue
happen without an ``await`` in between, so no event can fall in the gap.

Scope: one API process. A client that reconnects to a different replica falls back to
the persisted snapshot plus DB polling (see ``ReviewService.events``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

Event = dict[str, Any]


class ReviewRun:
    def __init__(self) -> None:
        self.history: list[Event] = []
        self.subscribers: set[asyncio.Queue[Event | None]] = set()
        self.done = False

    def publish(self, event: Event) -> None:
        self.history.append(event)
        for q in self.subscribers:
            q.put_nowait(event)

    def finish(self) -> None:
        self.done = True
        for q in self.subscribers:
            q.put_nowait(None)


class ReviewHub:
    def __init__(self) -> None:
        self._runs: dict[str, ReviewRun] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def start(self, review_id: str, coro_factory: Any) -> ReviewRun:
        run = ReviewRun()
        self._runs[review_id] = run
        task = asyncio.create_task(coro_factory(run))
        self._tasks.add(task)

        def _done(t: asyncio.Task[None]) -> None:
            self._tasks.discard(t)
            run.finish()
            # Keep the finished run briefly so late subscribers still get a full replay.
            asyncio.get_running_loop().call_later(60, self._runs.pop, review_id, None)

        task.add_done_callback(_done)
        return run

    def get(self, review_id: str) -> ReviewRun | None:
        return self._runs.get(review_id)

    async def subscribe(self, run: ReviewRun) -> AsyncIterator[Event]:
        q: asyncio.Queue[Event | None] = asyncio.Queue()
        snapshot = list(run.history)
        done = run.done
        if not done:
            run.subscribers.add(q)
        try:
            for ev in snapshot:
                yield ev
            if done:
                return
            while True:
                item = await q.get()
                if item is None:
                    return
                yield item
        finally:
            run.subscribers.discard(q)

    async def wait_idle(self) -> None:
        """Test/shutdown helper: wait for all running reviews to finish."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
