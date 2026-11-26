"""pgvector storage + hybrid retrieval (dense HNSW + Postgres full-text, fused with RRF)."""

from __future__ import annotations

import logging
from typing import Any, cast

import numpy as np
from psycopg import AsyncConnection

from .chunking import Chunk

log = logging.getLogger(__name__)
RRF_K = 60

INSERT_SQL = """
INSERT INTO policy_chunks
  (id, doc_id, doc_title, section_path, tiers, content, embed_text, embedding, version, effective_date, category)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

# One statement: dense top-k and keyword top-k (both tier-filtered), fused by Reciprocal Rank Fusion.
HYBRID_SQL = """
WITH sem AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(qvec)s) AS r
    FROM policy_chunks WHERE tiers && %(tiers)s
    ORDER BY embedding <=> %(qvec)s LIMIT %(k)s
),
kw AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(fts, q) DESC) AS r
    FROM policy_chunks, websearch_to_tsquery('english', %(qtext)s) q
    WHERE fts @@ q AND tiers && %(tiers)s
    ORDER BY ts_rank_cd(fts, q) DESC LIMIT %(k)s
),
fused AS (
    SELECT id, sem.r AS dense_rank, kw.r AS fts_rank,
           COALESCE(1.0 / (60 + sem.r), 0) + COALESCE(1.0 / (60 + kw.r), 0) AS rrf  -- RRF, k = RRF_K = 60
    FROM sem FULL JOIN kw USING (id)
)
SELECT c.id, c.doc_id, c.doc_title, c.section_path, c.tiers, c.content, c.embed_text,
       f.rrf::float AS rrf, f.dense_rank, f.fts_rank
FROM fused f JOIN policy_chunks c USING (id)
ORDER BY f.rrf DESC
LIMIT %(limit)s
"""

# Fallback when the embedding/vector path fails (or the chaos "rag_down" flag is set).
KEYWORD_SQL = """
SELECT c.id, c.doc_id, c.doc_title, c.section_path, c.tiers, c.content, c.embed_text,
       ts_rank_cd(c.fts, q)::float AS rrf, NULL::bigint AS dense_rank,
       row_number() OVER (ORDER BY ts_rank_cd(c.fts, q) DESC) AS fts_rank
FROM policy_chunks c, websearch_to_tsquery('english', %(qtext)s) q
WHERE c.fts @@ q AND c.tiers && %(tiers)s
ORDER BY rrf DESC
LIMIT %(limit)s
"""


async def replace_all(conn: AsyncConnection, chunks: list[Chunk], vectors: list[list[float]]) -> None:
    rows = [
        (c.id, c.doc_id, c.doc_title, c.section_path, c.tiers, c.content, c.embed_text,
         np.asarray(v, dtype=np.float32), c.version, c.effective_date, c.category)
        for c, v in zip(chunks, vectors, strict=True)
    ]
    async with conn.transaction():
        await conn.execute("TRUNCATE policy_chunks")
        async with conn.cursor() as cur:
            await cur.executemany(INSERT_SQL, rows)


async def hybrid_search(
    conn: AsyncConnection, qvec: list[float], qtext: str, tiers: list[str], *, k: int = 40, limit: int = 20
) -> list[dict]:
    params = {"qvec": np.asarray(qvec, dtype=np.float32), "qtext": qtext, "tiers": tiers, "k": k, "limit": limit}
    async with conn.transaction():
        try:  # pgvector ≥ 0.8: keep recall when the tier filter prunes HNSW candidates
            await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        except Exception:
            log.debug("hnsw.iterative_scan not supported; continuing")
        cur = await conn.execute(HYBRID_SQL, params)
        return cast(list[dict[str, Any]], await cur.fetchall())  # pool uses dict_row


async def keyword_search(conn: AsyncConnection, qtext: str, tiers: list[str], *, limit: int = 20) -> list[dict]:
    cur = await conn.execute(KEYWORD_SQL, {"qtext": qtext, "tiers": tiers, "limit": limit})
    return cast(list[dict[str, Any]], await cur.fetchall())  # pool uses dict_row
