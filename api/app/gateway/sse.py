"""Server-Sent Events helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi.responses import StreamingResponse

HEARTBEAT_S = 15.0
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",  # disable proxy buffering (nginx and friends)
    "Connection": "keep-alive",
}


def format_sse(event: str, data: Any) -> str:
    payload = json.dumps(data, separators=(",", ":"), default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def _with_heartbeat(events: AsyncIterator[dict[str, Any]], interval: float) -> AsyncIterator[str]:
    """Interleave ``: ping`` comments while the source is idle, so proxies keep the
    connection open during long model turns. The source is never cancelled by a heartbeat."""
    it = events.__aiter__()
    nxt: asyncio.Future[dict[str, Any]] = asyncio.ensure_future(it.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({nxt}, timeout=interval)
            if not done:
                yield ": ping\n\n"
                continue
            try:
                ev = nxt.result()
            except StopAsyncIteration:
                return
            yield format_sse(ev["event"], ev["data"])
            nxt = asyncio.ensure_future(it.__anext__())
    finally:
        if not nxt.done():
            nxt.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await nxt
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()


def sse_response(events: AsyncIterator[dict[str, Any]], heartbeat_s: float = HEARTBEAT_S) -> StreamingResponse:
    return StreamingResponse(_with_heartbeat(events, heartbeat_s), media_type="text/event-stream",
                             headers=SSE_HEADERS)
