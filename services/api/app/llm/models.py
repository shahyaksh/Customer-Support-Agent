"""Generative model chains (Gemini + Groq free tiers) with observable, per-call failover.

`PLANNER_MODELS` / `ANSWER_MODELS` are ordered "provider:model" lists; entries whose provider has no
API key are skipped, so the app runs on Gemini alone and picks Groq up as soon as GROQ_API_KEY is set.
Every attempt is a span (prompt, tokens, cost, TTFT); a failover emits a `data-fallback` UI part.
A model that answered a real 429 cools down for the provider's suggested delay and is skipped meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from pydantic import BaseModel

from ..config import get_settings
from ..obs import events
from ..obs.tracer import current_trace, span
from ..resilience import ChaosFlags
from .pricing import cost_usd
from .quota import cooling_down, is_rate_limit, retry_after_s, start_cooldown

log = logging.getLogger(__name__)
SchemaT = TypeVar("SchemaT", bound=BaseModel)
MessageLike = BaseMessage | tuple[str, str]


@dataclass(frozen=True)
class ModelRef:
    provider: str
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


class AllModelsFailedError(RuntimeError):
    """Every model in the chain failed; callers switch to a deterministic degraded reply."""


class SimulatedRateLimitError(RuntimeError):
    """Chaos: the primary model answers 429."""


def model_chain(spec: str) -> list[ModelRef]:
    s = get_settings()
    keys = {"groq": s.groq_api_key, "gemini": s.google_api_key}
    refs: list[ModelRef] = []
    for item in spec.split(","):
        provider, _, model = item.strip().partition(":")
        if keys.get(provider) and model:
            refs.append(ModelRef(provider, model))
    return refs


_MODELS: dict[tuple[ModelRef, float, int, bool], BaseChatModel] = {}


def chat_model(ref: ModelRef, *, temperature: float, max_tokens: int, streaming: bool) -> BaseChatModel:
    key = (ref, temperature, max_tokens, streaming)
    if key not in _MODELS:
        s = get_settings()
        if ref.provider == "groq":
            from langchain_groq import ChatGroq

            extra: dict[str, Any] = {"reasoning_effort": "low"} if "reasoning_effort" in ChatGroq.model_fields else {}
            _MODELS[key] = ChatGroq(model=ref.model, api_key=s.groq_api_key, temperature=temperature,  # type: ignore[arg-type]
                                    max_tokens=max_tokens, max_retries=0, timeout=s.llm_timeout_s,
                                    streaming=streaming, **extra)
        else:
            from langchain_google_genai import ChatGoogleGenerativeAI

            sampling = {} if ref.model.startswith("gemini-3.5") else {"temperature": temperature}  # 3.5: fixed sampling
            _MODELS[key] = ChatGoogleGenerativeAI(model=ref.model, google_api_key=s.google_api_key,  # type: ignore[arg-type]
                                                  max_output_tokens=max_tokens, max_retries=0,
                                                  timeout=s.llm_timeout_s, **sampling)
    return _MODELS[key]


# ── helpers ────────────────────────────────────────────────────────────────

_EMAIL_RE = re.compile(r"([\w.+-])[\w.+-]*@([\w-]+(?:\.[\w-]+)+)")
_CODE_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")


def redact(text: str) -> str:
    """Mask emails and 6-digit codes before prompts are shown in the drawer or persisted."""
    return _CODE_RE.sub("••••••", _EMAIL_RE.sub(r"\1•••@\2", text))


def _as_role_content(messages: Sequence[MessageLike]) -> list[dict[str, str]]:
    out = []
    for m in messages:
        if isinstance(m, tuple):
            role, content = m
        else:
            role, content = m.type, m.text if isinstance(m.text, str) else str(m.content)
        out.append({"role": role, "content": redact(str(content))[:4000]})
    return out


def _usage(message: Any) -> tuple[int, int, int]:
    usage = getattr(message, "usage_metadata", None) or {}
    cached = (usage.get("input_token_details") or {}).get("cache_read", 0) or 0
    return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), int(cached)


def _chunk_text(chunk: Any) -> str:
    text = getattr(chunk, "text", "")  # a str property in langchain-core 1.x (calling it is deprecated)
    return str(text) if isinstance(text, str) else ""


def _chaos(flags: ChaosFlags | None, position: int) -> None:
    if flags is None or position > 0:
        return  # only the primary model is broken, so failover has somewhere to go
    if flags.llm_429:
        raise SimulatedRateLimitError("429 Too Many Requests (chaos)")
    if flags.llm_timeout:
        raise TimeoutError("primary model timed out (chaos)")


def notify_fallback(role: str, source: str, target: str | None, reason: str) -> None:
    """Show a degraded call in the drawer (a transient `data-fallback` part); a no-op outside a graph run."""
    from langgraph.config import get_stream_writer

    with contextlib.suppress(Exception):  # outside a graph run there is no stream writer
        get_stream_writer()(events.data("fallback", {"role": role, "from": source, "to": target,
                                                     "reason": reason[:200]}, transient=True))


def _emit_fallback(failed: ModelRef, nxt: ModelRef | None, exc: BaseException, role: str) -> None:
    log.warning("%s failed for %s (%s: %s); next=%s", failed.label, role, type(exc).__name__, exc,
                nxt.label if nxt else None)
    if is_rate_limit(exc) and not isinstance(exc, SimulatedRateLimitError):  # chaos is per session: no cooldown
        start_cooldown(failed.label, retry_after_s(exc))
    notify_fallback(role, failed.label, nxt.label if nxt else None, f"{type(exc).__name__}: {str(exc)[:160]}")


def _skip_cooling(refs: list[ModelRef], i: int, role: str) -> bool:
    """Skip a rate-limited model while it cools down, unless it is the last one left to try."""
    left = cooling_down(refs[i].label)
    if left <= 0 or i == len(refs) - 1:
        return False
    notify_fallback(role, refs[i].label, refs[i + 1].label, f"rate-limited (429); cooling down for {left:.0f}s")
    return True


def _span_attrs(ref: ModelRef, role: str, previous: ModelRef | None, messages: Sequence[MessageLike]) -> dict[str, Any]:
    attrs: dict[str, Any] = {"gen_ai.request.model": ref.model, "gen_ai.provider.name": ref.provider,
                             "gen_ai.operation.name": "chat", "role": role,
                             "gen_ai.input.messages": _as_role_content(messages)}
    if previous is not None:
        attrs["fallback_from"] = previous.label
    return attrs


def _record_usage(rec: dict[str, Any], ref: ModelRef, message: Any, *, est_text: str = "",
                  est_prompt: str = "") -> None:
    inp, out, cached = _usage(message)
    estimated = False
    if inp == 0 and out == 0 and (est_text or est_prompt):  # some streams omit usage; estimate ~4 chars/token
        inp, out, estimated = len(est_prompt) // 4, len(est_text) // 4, True
    rec["attrs"].update({"gen_ai.usage.input_tokens": inp, "gen_ai.usage.output_tokens": out,
                         "gen_ai.usage.cache_read.input_tokens": cached, "usage_estimated": estimated,
                         "cost_usd": cost_usd(ref.model, inp, out, cached)})


# ── public API ─────────────────────────────────────────────────────────────


async def structured_call(
    schema: type[SchemaT], messages: Sequence[MessageLike], *, role: str, temperature: float = 0.2,
    max_tokens: int = 600, flags: ChaosFlags | None = None, spec: str | None = None,
) -> tuple[SchemaT, ModelRef]:
    refs = model_chain(spec or get_settings().planner_models)
    errors: list[str] = []
    for i, ref in enumerate(refs):
        if _skip_cooling(refs, i, role):
            errors.append(f"{ref.label}: cooling down")
            continue
        model = chat_model(ref, temperature=temperature, max_tokens=max_tokens, streaming=False)
        try:
            async with span(f"chat {ref.model}", "llm", **_span_attrs(ref, role, refs[i - 1] if i else None,
                                                                       messages)) as rec:
                _chaos(flags, i)
                kwargs: dict[str, Any] = {"method": "json_schema", "include_raw": True}
                if ref.provider == "groq":
                    kwargs["strict"] = True
                runnable = model.with_structured_output(schema, **kwargs)
                async with asyncio.timeout(get_settings().llm_timeout_s):
                    out = await runnable.ainvoke(list(messages))
                if not isinstance(out, dict) or out.get("parsed") is None:
                    detail = out.get("parsing_error") if isinstance(out, dict) else out
                    raise ValueError(f"invalid structured output: {detail}")
                parsed = out["parsed"]
                _record_usage(rec, ref, out["raw"])
                return parsed, ref  # type: ignore[return-value]
        except Exception as exc:
            errors.append(f"{ref.label}: {type(exc).__name__}")
            _emit_fallback(ref, refs[i + 1] if i + 1 < len(refs) else None, exc, role)
    raise AllModelsFailedError("; ".join(errors) or "no generative model configured")


async def stream_text(
    messages: Sequence[MessageLike], *, role: str, flags: ChaosFlags | None = None, temperature: float = 0.3,
    max_tokens: int = 700, spec: str | None = None, first_token_timeout_s: float | None = None,
) -> AsyncIterator[str]:
    """Yield answer text (never reasoning). Fails over only before the first token."""
    s = get_settings()
    refs = model_chain(spec or s.answer_models)
    errors: list[str] = []
    prompt_chars = "".join(m[1] if isinstance(m, tuple) else str(m.content) for m in messages)
    for i, ref in enumerate(refs):
        if _skip_cooling(refs, i, role):
            errors.append(f"{ref.label}: cooling down")
            continue
        model = chat_model(ref, temperature=temperature, max_tokens=max_tokens, streaming=True)
        started = False
        try:
            async with span(f"chat {ref.model}", "llm", **_span_attrs(ref, role, refs[i - 1] if i else None,
                                                                       messages)) as rec:
                _chaos(flags, i)
                iterator = model.astream(list(messages)).__aiter__()
                aggregate: Any = None
                reasoning: list[str] = []
                text_out: list[str] = []
                while True:
                    try:
                        if started:
                            chunk = await iterator.__anext__()
                        else:
                            chunk = await asyncio.wait_for(iterator.__anext__(),
                                                           timeout=first_token_timeout_s or s.llm_timeout_s)
                    except StopAsyncIteration:
                        break
                    aggregate = chunk if aggregate is None else aggregate + chunk
                    if r := (getattr(chunk, "additional_kwargs", None) or {}).get("reasoning_content"):
                        reasoning.append(r)
                    if text := _chunk_text(chunk):
                        if not started:
                            started = True
                            trace = current_trace.get()
                            rec["attrs"]["gen_ai.response.time_to_first_chunk_ms"] = (
                                round(trace.now_ms() - rec["start_ms"], 1) if trace else None)
                        text_out.append(text)
                        yield text
                if not text_out:
                    raise ValueError("model returned an empty response")
                _record_usage(rec, ref, aggregate, est_text="".join(text_out), est_prompt=prompt_chars)
                if reasoning:
                    rec["attrs"]["reasoning"] = redact("".join(reasoning))[:2000]
            return
        except Exception as exc:
            if started:
                raise
            errors.append(f"{ref.label}: {type(exc).__name__}")
            _emit_fallback(ref, refs[i + 1] if i + 1 < len(refs) else None, exc, role)
    raise AllModelsFailedError("; ".join(errors) or "no generative model configured")
