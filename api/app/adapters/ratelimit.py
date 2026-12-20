"""Token-bucket rate limiters: in-memory (single process) and Redis (shared across replicas).

Same algorithm as the sibling ``llm-gateway`` project: capacity = per-minute limit,
refill = limit/60 tokens per second. The Redis variant does the read-modify-write in
one Lua script using the Redis server clock, so replicas cannot race or disagree.
"""

from __future__ import annotations

import asyncio
import time

from redis.asyncio import Redis


class MemoryTokenBucket:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = asyncio.Lock()

    async def allow(self, key: str, per_minute: int) -> tuple[bool, float]:
        capacity, rate = float(per_minute), per_minute / 60.0
        async with self._lock:
            now = time.monotonic()
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + (now - last) * rate)
            if tokens >= 1:
                self._buckets[key] = (tokens - 1, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, (1 - tokens) / rate


_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, math.ceil(capacity / rate) * 2)
return {allowed, tostring((1 - tokens) / rate)}
"""


class RedisTokenBucket:
    def __init__(self, redis: Redis) -> None:
        self._script = redis.register_script(_TOKEN_BUCKET_LUA)

    async def allow(self, key: str, per_minute: int) -> tuple[bool, float]:
        allowed, retry = await self._script(keys=[f"crs:rl:{key}"], args=[per_minute, per_minute / 60.0])
        return bool(int(allowed)), max(0.0, float(retry))
