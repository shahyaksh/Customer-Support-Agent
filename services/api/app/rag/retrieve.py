"""Tier-filtered hybrid retrieval → cross-encoder rerank → confidence signals for the gate."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import asdict, dataclass, field

from ..db import get_pool
from .embed import aembed_query, arerank_scores
from .spoken import numerals
from .store import hybrid_search, keyword_search

log = logging.getLogger(__name__)
TOP_K = 3
RERANK_CANDIDATES = 10
_PREAMBLE_RE = re.compile(
    r"^(?:(?:hi|hello|hey|um+|uh+|erm|so|okay|ok|well|and|also|right|yeah|yes|sorry|thanks|thank you|"
    r"quick question|actually|basically)(?:\s+there)?\b[\s,.!?:;-]*)+",
    re.IGNORECASE,
)


def readings(query: str) -> list[str]:
    """The question as said, plus each of its sentences with spoken preamble stripped.

    Spoken turns wrap questions in greetings and fillers ("Hello! Um, so we had an outage. Are we owed
    credits?"), and the MiniLM cross-encoder scores those near zero even when the right section ranks first.
    Scoring each sentence too recovers the signal. The full question is always one of the readings, so this
    can only lift confidence where one sentence matches clearly.
    """
    out = [query.strip()]
    for sentence in re.split(r"(?<=[.?!])\s+", query.strip()):
        cleaned = _PREAMBLE_RE.sub("", sentence).strip()
        if len(cleaned.split()) > 4:
            cleaned = re.sub(r"^\w+,\s+", "", cleaned)  # a stray leading word, often a mis-heard greeting
        if len(cleaned.split()) >= 3:
            out.append(cleaned)
    out += [numerals(r) for r in out]  # "forty nine dollars" → "$49", as the policies write it
    return list(dict.fromkeys(out))


@dataclass
class Hit:
    id: str
    doc_id: str
    doc_title: str
    section_path: str
    tiers: list[str]
    content: str
    rrf: float
    dense_rank: int | None
    fts_rank: int | None
    rerank: float = 0.0


@dataclass
class Retrieval:
    query: str
    tiers: list[str]
    mode: str  # "hybrid" | "keyword" | "unavailable"
    hits: list[Hit] = field(default_factory=list)
    candidates: int = 0

    @property
    def top_score(self) -> float:
        return max((h.rerank for h in self.hits), default=0.0)

    @property
    def margin(self) -> float:
        return self.hits[0].rerank - self.hits[1].rerank if len(self.hits) > 1 else self.top_score

    def to_part_data(self) -> dict:
        return {
            "query": self.query,
            "tiers": self.tiers,
            "mode": self.mode,
            "candidates": self.candidates,
            "top_score": round(self.top_score, 4),
            "hits": [
                {**{k: v for k, v in asdict(h).items() if k != "content"}, "snippet": h.content[:280]}
                for h in self.hits
            ],
        }


def tiers_for(tier: str | None, verified: bool) -> list[str]:
    """Unverified callers only see public ('all') sections; tier-specific clauses need verification."""
    return ["all", tier] if verified and tier else ["all"]


async def _candidates(query: str, tiers: list[str], force_keyword: bool) -> tuple[list[dict], str]:
    pool = get_pool()
    assert pool is not None
    try:
        if force_keyword:
            raise RuntimeError("vector search disabled (chaos: rag_down)")
        qvec = await aembed_query(query)
        async with pool.connection() as conn:
            return await hybrid_search(conn, qvec, query, tiers), "hybrid"
    except Exception as exc:  # degrade to keyword-only rather than failing the turn
        log.warning("hybrid search failed (%s); falling back to keyword search", exc)
        async with pool.connection() as conn:
            return await keyword_search(conn, query, tiers), "keyword"


async def retrieve(query: str, *, tier: str | None, verified: bool, focus: str = "", context: str = "",
                   force_keyword: bool = False) -> Retrieval:
    """Hybrid search for the raw question *and* the intent-expanded query, reranked against both.

    Evals: raw questions rank best (hit@3 100%), expanded ones make the reranker confident (mean top
    score 0.81 → 0.96), and the gate needs that confidence. Taking the max of both gets both. The raw
    question is read sentence by sentence too (``readings``), so spoken preambles don't sink it, and a
    short follow-up is also read after the caller's previous question (``context``).
    """
    tiers = tiers_for(tier, verified)
    if get_pool() is None:
        return Retrieval(query=query, tiers=tiers, mode="unavailable")
    expanded = f"{query} — {focus}" if focus else ""
    in_context = numerals(f"{context} {query}") if context else ""
    searches = [_candidates(q, tiers, force_keyword) for q in (query, expanded, in_context) if q]
    results = await asyncio.gather(*searches)
    mode = "keyword" if any(m == "keyword" for _, m in results) else "hybrid"
    merged: dict[str, dict] = {}
    for rows_for_query, _ in results:
        for r in rows_for_query[:RERANK_CANDIDATES]:
            merged.setdefault(r["id"], r)
    rows = list(merged.values())
    candidates = rows
    texts = [r["embed_text"] for r in candidates]
    said = readings(query) + ([in_context] if in_context else [])
    score_sets = await asyncio.gather(*[arerank_scores(q, texts) for q in [*said, expanded] if q])
    # ranking = the caller's own words (raw questions rank best in evals); confidence also counts the expansion
    raw_scores = [max(column) for column in zip(*score_sets[: len(said)], strict=True)] if candidates else []
    scores = [max(column) for column in zip(*score_sets, strict=True)] if candidates else []
    hits = [
        Hit(id=r["id"], doc_id=r["doc_id"], doc_title=r["doc_title"], section_path=r["section_path"],
            tiers=list(r["tiers"]), content=r["content"], rrf=float(r["rrf"]),
            dense_rank=r["dense_rank"], fts_rank=r["fts_rank"], rerank=s)
        for r, s in zip(candidates, scores, strict=True)
    ]
    order = sorted(range(len(hits)), key=lambda i: (raw_scores[i], hits[i].rerank), reverse=True)
    hits = [hits[i] for i in order]
    return Retrieval(query=expanded or query, tiers=tiers, mode=mode, hits=hits[:TOP_K], candidates=len(rows))
