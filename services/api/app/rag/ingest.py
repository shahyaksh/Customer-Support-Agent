"""Chunk → embed → load the policy corpus.  Usage: python -m app.rag.ingest"""

from __future__ import annotations

import asyncio
import logging

from ..config import DATA_DIR
from ..db import close_pool, ensure_schema, open_pool
from .chunking import chunk_corpus
from .embed import embed_passages
from .store import replace_all

log = logging.getLogger(__name__)


async def ingest() -> int:
    chunks = chunk_corpus(DATA_DIR / "policies")
    vectors = await asyncio.to_thread(embed_passages, [c.embed_text for c in chunks])
    pool = await open_pool()
    if pool is None:
        raise SystemExit("DATABASE_URL is unreachable; start Postgres or set the Neon URL")
    await ensure_schema(pool)
    async with pool.connection() as conn:
        await replace_all(conn, chunks, vectors)
    return len(chunks)


async def _main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        n = await ingest()
        print(f"ingested {n} chunks")
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(_main())
