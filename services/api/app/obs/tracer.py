"""Per-turn tracing for the observability drawer.

Spans use OpenTelemetry GenAI-style attribute names (gen_ai.*), so exporting to Langfuse/OTel later
is a mapping, not a rewrite. The stream mapper drains new spans after every graph step and sends
them as transient `data-span` parts.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Trace:
    turn_id: str
    session_id: str
    channel: str
    t0: float = field(default_factory=time.perf_counter)
    spans: list[dict[str, Any]] = field(default_factory=list)
    first_text_ms: float | None = None
    _cursor: int = 0

    def now_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000, 1)

    def mark_first_text(self) -> None:
        if self.first_text_ms is None:
            self.first_text_ms = self.now_ms()

    def drain(self) -> list[dict[str, Any]]:
        new = self.spans[self._cursor:]
        self._cursor = len(self.spans)
        return new

    def totals(self) -> dict[str, Any]:
        def attr(span: dict[str, Any], key: str) -> float:
            value = span["attrs"].get(key) or 0
            return float(value) if isinstance(value, int | float) else 0.0

        model_spans = [s for s in self.spans if s["kind"] in ("llm", "decision")]
        return {
            "input_tokens": int(sum(attr(s, "gen_ai.usage.input_tokens") for s in model_spans)),
            "output_tokens": int(sum(attr(s, "gen_ai.usage.output_tokens") for s in model_spans)),
            "cached_tokens": int(sum(attr(s, "gen_ai.usage.cache_read.input_tokens") for s in model_spans)),
            "cost_usd": round(sum(attr(s, "cost_usd") for s in model_spans), 6),
            "llm_calls": sum(1 for s in self.spans if s["kind"] == "llm"),
            "decision_calls": sum(1 for s in self.spans if s["kind"] == "decision"),
            "tool_calls": sum(1 for s in self.spans if s["kind"] == "tool"),
            "errors": sum(1 for s in self.spans if s["status"] == "error"),
            "fallbacks": sum(1 for s in self.spans if s["attrs"].get("fallback_from")),
            "latency_ms": self.now_ms(),
            "ttft_ms": self.first_text_ms,
        }


current_trace: ContextVar[Trace | None] = ContextVar("current_trace", default=None)


@asynccontextmanager
async def span(name: str, kind: str, **attrs: Any) -> AsyncGenerator[dict[str, Any]]:
    """Record a timed span on the current turn's trace (no-op outside a turn)."""
    trace = current_trace.get()
    start_ms = trace.now_ms() if trace else 0.0
    record: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "name": name, "kind": kind, "start_ms": start_ms,
                              "duration_ms": 0.0, "status": "ok", "attrs": dict(attrs)}
    try:
        yield record
    except BaseException as exc:
        record["status"] = "error"
        record["attrs"]["error.type"] = type(exc).__name__
        record["attrs"]["error.message"] = str(exc)[:300]
        raise
    finally:
        if trace is not None:
            record["duration_ms"] = round(trace.now_ms() - start_ms, 1)
            trace.spans.append(record)
