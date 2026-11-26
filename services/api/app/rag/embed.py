"""Local ONNX embedding + cross-encoder reranking (fastembed). Free, no rate limits."""

from __future__ import annotations

import asyncio
import math
import os
from functools import lru_cache

from fastembed import TextEmbedding
from fastembed.rerank.cross_encoder import TextCrossEncoder

EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # 384-d
RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
CACHE_DIR = os.getenv("FASTEMBED_CACHE_PATH")  # baked into the Docker image


@lru_cache(maxsize=1)
def _embedder() -> TextEmbedding:
    return TextEmbedding(EMBED_MODEL, cache_dir=CACHE_DIR)


@lru_cache(maxsize=1)
def _reranker() -> TextCrossEncoder:
    return TextCrossEncoder(RERANK_MODEL, cache_dir=CACHE_DIR)


def warm_up() -> None:
    """Load both models (first call downloads ~150 MB unless baked into the image)."""
    embed_query("warm up")
    rerank_scores("warm up", ["warm up"])


def embed_passages(texts: list[str]) -> list[list[float]]:
    return [v.tolist() for v in _embedder().passage_embed(texts)]


def embed_query(text: str) -> list[float]:
    return next(iter(_embedder().query_embed(text))).tolist()


def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def rerank_scores(query: str, docs: list[str]) -> list[float]:
    """Calibrated-ish relevance in [0, 1]: fastembed returns raw logits, so apply a sigmoid."""
    if not docs:
        return []
    return [sigmoid(float(s)) for s in _reranker().rerank(query, docs)]


async def aembed_query(text: str) -> list[float]:
    return await asyncio.to_thread(embed_query, text)


async def arerank_scores(query: str, docs: list[str]) -> list[float]:
    return await asyncio.to_thread(rerank_scores, query, docs)
