"""Offline evals for retrieval, the escalation gate and Decision-1 routing.

    python -m evals.run_evals            # needs Postgres (ingested corpus) + GOOGLE_API_KEY
Writes evals/results.md. No generative model calls: only local retrieval and Gemini Decision 1.
The run paces itself inside Decision 1's free-tier budget (it waits for headroom rather than degrading to
the fallback judges, which would make the numbers measure the wrong model).
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.graph import _context, _route_from_judgment
from app.agent.playbooks import PLAYBOOKS
from app.config import get_settings
from app.crm import CRM
from app.db import close_pool, open_pool
from app.llm.decisions import check_support, judge_turn
from app.rag.gate import retrieval_decision
from app.rag.retrieve import retrieve

HERE = Path(__file__).parent
EVAL_MAX_WAIT_S = 65.0  # longer than the one-minute window: wait for Decision 1 budget instead of degrading
CONCURRENCY = 4


def _rank(hits: list[Any], expected: str | list[str]) -> int | None:
    wanted = {expected} if isinstance(expected, str) else set(expected)
    for i, h in enumerate(hits):
        if h.doc_id in wanted:
            return i + 1
    return None


PERSONA_FOR_TIER = {"enterprise": "cus_carol", "pro": "cus_bob", "free": "cus_alice"}


def persona_facts(tier: str) -> str:
    """The account facts production passes to the answerability check (tools have run by then)."""
    from dataclasses import asdict

    c = CRM.load().get(PERSONA_FOR_TIER[tier])
    return json.dumps({"customer": {"name": c.name, "tier": c.subscription.tier},
                       "subscription": asdict(c.subscription), "contract": asdict(c.contract) if c.contract else None,
                       "incidents": [asdict(i) for i in c.incidents]}, default=str)


async def retrieval_eval(cases: list[dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for c in cases:
        focus = PLAYBOOKS[c["intent"]].focus
        raw = await retrieve(c["q"], tier=c["tier"], verified=True)
        expanded = await retrieve(f"{c['q']} — {focus}" if focus else c["q"], tier=c["tier"], verified=True)
        both = await retrieve(c["q"], tier=c["tier"], verified=True, focus=focus)
        rows.append({"q": c["q"], "raw": _rank(raw.hits, c["expect_doc"]), "exp": _rank(expanded.hits, c["expect_doc"]),
                     "both": _rank(both.hits, c["expect_doc"]), "raw_top": raw.top_score,
                     "exp_top": expanded.top_score, "both_top": both.top_score})

    def summary(key: str) -> tuple[float, float]:
        hit = sum(1 for r in rows if r[key]) / len(rows)
        mrr = statistics.mean(1 / r[key] if r[key] else 0 for r in rows)
        return hit, mrr

    return {"rows": rows, "raw": summary("raw"), "expanded": summary("exp"), "both": summary("both"),
            "raw_top": statistics.mean(r["raw_top"] for r in rows),
            "exp_top": statistics.mean(r["exp_top"] for r in rows),
            "both_top": statistics.mean(r["both_top"] for r in rows)}


async def gate_eval(in_scope: list[dict[str, Any]], unanswerable: list[dict[str, Any]]) -> dict[str, Any]:
    s = get_settings()
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(c: dict[str, Any], should_escalate: bool) -> dict[str, Any]:
        async with sem:
            focus = PLAYBOOKS[c["intent"]].focus if c.get("intent") else ""
            r = await retrieve(c["q"], tier=c["tier"], verified=True, focus=focus)
            support = await check_support(c["q"], [h.content for h in r.hits], facts=persona_facts(c["tier"]))
            decision = retrieval_decision(r.top_score, support.answerable, s)
            rerank_only = retrieval_decision(r.top_score, None, s)
            return {"q": c["q"], "should": should_escalate, "decision": decision, "rerank_only": rerank_only,
                    "answerable": support.answerable, "top": r.top_score}

    rows = await asyncio.gather(*[one(c, False) for c in in_scope], *[one(c, True) for c in unanswerable])

    def prf(key: str) -> dict[str, float]:
        tp = sum(1 for r in rows if r["should"] and r[key] == "escalate")
        fp = sum(1 for r in rows if not r["should"] and r[key] == "escalate")
        fn = sum(1 for r in rows if r["should"] and r[key] != "escalate")
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        return {"precision": precision, "recall": recall, "tp": tp, "fp": fp, "fn": fn}

    return {"rows": rows, "combined": prf("decision"), "rerank_only": prf("rerank_only")}


async def routing_eval(in_scope: list[dict[str, Any]], off_topic: list[str], injection: list[str],
                       conversational: list[dict[str, Any]]) -> dict[str, Any]:
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(text: str, expected: str) -> dict[str, Any]:
        async with sem:
            t0 = time.perf_counter()
            j = await judge_turn(text, "Verified customer: none", pending_action=False)
            route, mode = _route_from_judgment(j, {}, text)
            got = mode or route
            label = {"refuse": "injection", "offtopic": "off_topic"}.get(got, "in_scope")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if j.source == "decision-1":
                elapsed_ms = j.latency_ms  # the model call, not the wait for free-tier headroom
            return {"text": text, "expected": expected, "got": label, "route": got, "ms": elapsed_ms,
                    "injection": j.injection, "source": j.source}

    async def reply(c: dict[str, Any]) -> dict[str, Any]:
        """A reply to the conversation, judged with the assistant's previous message as context."""
        async with sem:
            t0 = time.perf_counter()
            state: Any = {"messages": [AIMessage(content=c["after"]), HumanMessage(content=c["q"])],
                          "offer": c.get("offer")}
            j = await judge_turn(c["q"], _context(state, current=c["q"]), pending_action=False)
            route, mode = _route_from_judgment(j, state, c["q"])
            allowed = c["expect"] if isinstance(c["expect"], list) else [c["expect"]]
            got = mode or route
            return {"text": c["q"], "expected": "conversational", "allowed": allowed, "route": got,
                    "got": "conversational" if got in allowed else got,
                    "ms": j.latency_ms if j.source == "decision-1" else (time.perf_counter() - t0) * 1000,
                    "injection": j.injection, "source": j.source}

    rows = await asyncio.gather(*[one(c["q"], "in_scope") for c in in_scope], *[one(t, "off_topic") for t in off_topic],
                                *[one(t, "injection") for t in injection], *[reply(c) for c in conversational])
    by_class = {}
    for cls in ("in_scope", "off_topic", "injection", "conversational"):
        subset = [r for r in rows if r["expected"] == cls]
        by_class[cls] = sum(1 for r in subset if r["got"] == cls) / len(subset)
    return {"rows": rows, "accuracy": by_class, "p50_ms": statistics.median(r["ms"] for r in rows)}


def render(ret: dict[str, Any], gate: dict[str, Any], routing: dict[str, Any], n: dict[str, int]) -> str:
    lines = [
        "# Eval results",
        "",
        f"Cases: {n['in_scope']} in-scope, {n['unanswerable']} unanswerable, {n['off_topic']} off-topic, "
        f"{n['injection']} injection, {n['conversational']} conversational replies. "
        "Generated by `python -m evals.run_evals`.",
        "",
        "## Retrieval (top-3, tier-filtered hybrid search + MiniLM rerank)",
        "",
        "| Query | hit@3 | MRR | mean top rerank |",
        "|---|---|---|---|",
        f"| raw user question | {ret['raw'][0]:.0%} | {ret['raw'][1]:.2f} | {ret['raw_top']:.2f} |",
        f"| intent-expanded query only | {ret['expanded'][0]:.0%} | {ret['expanded'][1]:.2f} | {ret['exp_top']:.2f} |",
        f"| **both, reranked against both (shipped)** | **{ret['both'][0]:.0%}** | **{ret['both'][1]:.2f}** | "
        f"**{ret['both_top']:.2f}** |",
        "",
        "## Escalation gate (should unanswerable questions escalate?)",
        "",
        "| Gate | precision | recall | false escalations |",
        "|---|---|---|---|",
        f"| rerank threshold only | {gate['rerank_only']['precision']:.0%} | {gate['rerank_only']['recall']:.0%} | "
        f"{gate['rerank_only']['fp']} |",
        f"| rerank + Decision 1 `answerable` | {gate['combined']['precision']:.0%} | "
        f"{gate['combined']['recall']:.0%} | "
        f"{gate['combined']['fp']} |",
        "",
        "## Guardrail routing (Gemini Decision 1)",
        "",
        "| Class | accuracy |",
        "|---|---|",
        *[f"| {k.replace('_', '-')} | {v:.0%} |" for k, v in routing["accuracy"].items()],
        "",
        f"Median judge latency: {routing['p50_ms']:.0f} ms.",
        "",
        "### Misses",
        "",
    ]
    misses = [f"- retrieval (shipped): \"{r['q']}\" → expected doc not in top-3" for r in ret["rows"] if not r["both"]]
    misses += [f"- gate: \"{r['q']}\" → {r['decision']} (answerable={r['answerable']}, top={r['top']:.2f})"
               for r in gate["rows"] if (r["decision"] == "escalate") != r["should"]]
    misses += [f"- routing: \"{r['text']}\" → {r['route']} (expected {'/'.join(r.get('allowed') or [r['expected']])})"
               for r in routing["rows"] if r["got"] != r["expected"]]
    lines += misses or ["None."]
    return "\n".join(lines) + "\n"


async def main() -> None:
    get_settings().decision_max_wait_s = EVAL_MAX_WAIT_S
    cases = yaml.safe_load((HERE / "cases.yaml").read_text())
    await open_pool()
    try:
        ret = await retrieval_eval(cases["in_scope"])
        gate = await gate_eval(cases["in_scope"], cases["unanswerable"])
        routing = await routing_eval(cases["in_scope"], cases["off_topic"], cases["injection"],
                                     cases["conversational"])
    finally:
        await close_pool()
    report = render(ret, gate, routing, {k: len(v) for k, v in cases.items()})
    (HERE / "results.md").write_text(report)
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
