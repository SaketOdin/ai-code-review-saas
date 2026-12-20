"""Similar-past-findings retrieval.

* ``HashingEmbedder`` - deterministic feature-hashing embedder (no model, no keys). It
  captures lexical overlap only; swapping in a real embedding model is a one-class
  change behind the same call signature.
* ``MemoryVectorIndex`` - brute-force cosine search, per process. Default for dev/tests.
* ``PgVectorIndex`` - Postgres + pgvector (``<=>`` cosine distance). The table is created
  by the Alembic migration ``0002`` only when the ``vector`` extension is available.

Every query is scoped by ``org_id``: findings never leak across tenants.
"""

from __future__ import annotations

import hashlib
import math
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.ports import SimilarFinding

DIM = 256
_TOKEN = re.compile(r"[a-z0-9_]+")


class HashingEmbedder:
    def __init__(self, dim: int = DIM) -> None:
        self.dim = dim

    def embed(self, text_: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _TOKEN.findall(text_.lower())
        grams = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:], strict=False)]
        for tok in grams:
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


class MemoryVectorIndex:
    def __init__(self) -> None:
        self._items: dict[str, list[tuple[str, str, list[float], dict[str, str]]]] = {}

    async def add(self, org_id: str, item_id: str, review_id: str, vector: list[float],
                  payload: dict[str, str]) -> None:
        self._items.setdefault(org_id, []).append((item_id, review_id, vector, payload))

    async def search(self, org_id: str, vector: list[float], limit: int,
                     exclude_review: str | None = None) -> list[SimilarFinding]:
        scored = [
            SimilarFinding(review_id=rid, title=p.get("title", ""), file=p.get("file", ""),
                           severity=p.get("severity", ""), score=round(_cosine(vector, v), 4))
            for _id, rid, v, p in self._items.get(org_id, [])
            if rid != exclude_review
        ]
        scored.sort(key=lambda s: s.score, reverse=True)
        return [s for s in scored[:limit] if s.score > 0]


class PgVectorIndex:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @staticmethod
    def _literal(vector: list[float]) -> str:
        return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"

    async def add(self, org_id: str, item_id: str, review_id: str, vector: list[float],
                  payload: dict[str, str]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO finding_vectors (id, org_id, review_id, title, file, severity, embedding) "
                    "VALUES (:id, :org, :rid, :title, :file, :sev, CAST(:v AS vector)) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": item_id, "org": org_id, "rid": review_id, "title": payload.get("title", ""),
                 "file": payload.get("file", ""), "sev": payload.get("severity", ""),
                 "v": self._literal(vector)},
            )

    async def search(self, org_id: str, vector: list[float], limit: int,
                     exclude_review: str | None = None) -> list[SimilarFinding]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT review_id, title, file, severity, "
                    "1 - (embedding <=> CAST(:v AS vector)) AS score FROM finding_vectors "
                    "WHERE org_id = :org AND review_id <> :ex "
                    "ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k"
                ),
                {"v": self._literal(vector), "org": org_id, "ex": exclude_review or "", "k": limit},
            )
            return [
                SimilarFinding(review_id=r[0], title=r[1], file=r[2], severity=r[3], score=round(float(r[4]), 4))
                for r in rows
                if float(r[4]) > 0
            ]
