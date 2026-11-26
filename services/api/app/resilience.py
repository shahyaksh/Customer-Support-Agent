"""Fault injection (Chaos menu), retries with jittered backoff, and a small circuit breaker."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, fields
from typing import Any, TypeVar, cast

from psycopg.types.json import Jsonb

from .db import get_pool

log = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass
class ChaosFlags:
    tool_timeout: bool = False   # account tools hang past their timeout
    tool_error: bool = False     # account tools return HTTP 500
    llm_429: bool = False        # primary generative model is rate-limited
    llm_timeout: bool = False    # primary generative model times out
    rag_down: bool = False       # vector search unavailable → keyword fallback
    decision_down: bool = False  # Decisions API unavailable → LLM classifier fallback

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)


_FLAGS: dict[str, ChaosFlags] = {}


def get_flags(session_id: str) -> ChaosFlags:
    return _FLAGS.get(session_id) or ChaosFlags()


def set_flags(session_id: str, **flags: bool) -> ChaosFlags:
    current = asdict(get_flags(session_id))
    current.update({k: bool(v) for k, v in flags.items() if k in current})
    _FLAGS[session_id] = ChaosFlags(**current)
    return _FLAGS[session_id]


async def load_flags(session_id: str) -> ChaosFlags:
    """Refresh this instance's copy from Postgres: on serverless hosting the Chaos menu and the next turn can run
    on different instances. Falls back to the in-process copy without a database."""
    pool = get_pool()
    if pool is None:
        return get_flags(session_id)
    try:
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT flags FROM chaos_flags WHERE session_id = %s", (session_id,))
            row = cast(dict[str, Any] | None, await cur.fetchone())  # the pool uses dict rows
    except Exception:  # a fault-injection lookup must never break a real turn
        log.warning("could not load chaos flags for %s", session_id[-8:], exc_info=True)
        return get_flags(session_id)
    known = {f.name for f in fields(ChaosFlags)}
    stored = dict(row["flags"]) if row else {}
    _FLAGS[session_id] = ChaosFlags(**{k: bool(v) for k, v in stored.items() if k in known})
    return _FLAGS[session_id]


async def save_flags(session_id: str, **flags: bool) -> ChaosFlags:
    await load_flags(session_id)
    updated = set_flags(session_id, **flags)
    if (pool := get_pool()) is not None:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO chaos_flags (session_id, flags) VALUES (%s, %s) "
                "ON CONFLICT (session_id) DO UPDATE SET flags = EXCLUDED.flags, updated_at = now()",
                (session_id, Jsonb(updated.to_dict())))
    return updated


class ToolError(Exception):
    """A (simulated) upstream service failure."""


class CircuitOpenError(Exception):
    """Calls are short-circuited while the breaker is open."""


class Breaker:
    """Opens after `threshold` consecutive failures; half-opens after `cooldown_s`."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 30.0) -> None:
        self.threshold, self.cooldown_s = threshold, cooldown_s
        self.failures = 0
        self.opened_at: float | None = None

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half_open" if time.monotonic() - self.opened_at >= self.cooldown_s else "open"

    def check(self) -> None:
        if self.state == "open":
            raise CircuitOpenError("circuit open")

    def success(self) -> None:
        self.failures, self.opened_at = 0, None

    def failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = time.monotonic()


_BREAKERS: dict[str, Breaker] = {}


def breaker(name: str) -> Breaker:
    return _BREAKERS.setdefault(name, Breaker())


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    base_delay_s: float = 0.3,
    retry_on: tuple[type[BaseException], ...] = (ToolError, TimeoutError),
    on_retry: Callable[[int, BaseException], Awaitable[None]] | None = None,
) -> T:
    """Exponential backoff with full jitter. Only for idempotent calls."""
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except retry_on as exc:
            if attempt == attempts:
                raise
            if on_retry is not None:
                await on_retry(attempt, exc)
            await asyncio.sleep(random.uniform(0, base_delay_s * 2 ** (attempt - 1)))
    raise AssertionError("unreachable")
