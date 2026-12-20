"""String key/value cache with TTL: in-memory or Redis."""

from __future__ import annotations

import time

from redis.asyncio import Redis


class MemoryCache:
    def __init__(self, max_items: int = 1024) -> None:
        self._data: dict[str, tuple[float, str]] = {}
        self._max = max_items

    async def get(self, key: str) -> str | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires, value = item
        if expires < time.monotonic():
            self._data.pop(key, None)
            return None
        return value

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        if len(self._data) >= self._max:
            # Drop the entry closest to expiry; good enough for a dev fallback.
            oldest = min(self._data, key=lambda k: self._data[k][0])
            self._data.pop(oldest, None)
        self._data[key] = (time.monotonic() + ttl_s, value)


class RedisCache:
    def __init__(self, redis: Redis, prefix: str = "crs:cache:") -> None:
        self._r = redis
        self._prefix = prefix

    async def get(self, key: str) -> str | None:
        value = await self._r.get(self._prefix + key)
        if value is None:
            return None
        return value.decode() if isinstance(value, bytes) else str(value)

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        await self._r.set(self._prefix + key, value, ex=ttl_s)
