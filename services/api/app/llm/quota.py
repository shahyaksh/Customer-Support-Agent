"""Free-tier quota awareness: route around a rate limit instead of spending calls on certain 429s.

Google AI Studio enforces per-project limits for each model: requests per minute (RPM), input tokens per
minute (TPM) and requests per day (RPD). On the free tier Gemini Decision 1 allows 200 RPM, 50K TPM and
10K RPD, and TPM is the one a busy minute exhausts (grounding checks carry the retrieved policy text).

`Quota` mirrors those limits with a sliding one-minute window plus a rolling day count:

* Before a call, ``delay_for(tokens, share)`` says how long until it fits under ``share`` × every limit.
  Callers wait if that is short and otherwise degrade to their fallback at once.
* Lower-priority callers pass a smaller ``share``: grounding checks stop at 70% of the budget, so the
  routing and injection judgment that guards every turn always finds headroom.
* A real 429 (the key is shared with an eval run or a second instance, or Google changed the limits)
  starts a cooldown for the server's suggested retry delay.

Generative models get the 429 cooldown only (their free-tier limits aren't tracked here): a model that
is cooling down is skipped in its failover chain rather than called again.
"""

from __future__ import annotations

import contextlib
import math
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..config import get_settings

WINDOW_S = 60.0
DAY_S = 86_400.0
DEFAULT_COOLDOWN_S = 30.0
MAX_COOLDOWN_S = 120.0
_RETRY_IN_RE = re.compile(r"retry in ([\d.]+)\s*s", re.IGNORECASE)


@dataclass
class Reservation:
    at: float
    tokens: int  # an estimate until the call returns, then the provider's count


@dataclass
class Quota:
    model: str
    rpm: int
    tpm: int
    rpd: int
    cooldown_until: float = 0.0
    rate_limited: int = 0  # real 429s seen
    _minute: deque[Reservation] = field(default_factory=deque, repr=False)
    _day: deque[float] = field(default_factory=deque, repr=False)

    def _prune(self, now: float) -> None:
        while self._minute and now - self._minute[0].at >= WINDOW_S:
            self._minute.popleft()
        while self._day and now - self._day[0] >= DAY_S:
            self._day.popleft()

    def delay_for(self, tokens: int, share: float = 1.0, now: float | None = None) -> float:
        """Seconds until a call of about ``tokens`` input tokens fits under ``share`` of every limit.

        0 means now; ``inf`` means not within the minute window (too big, or the day's requests are spent).
        """
        now = time.monotonic() if now is None else now
        self._prune(now)
        max_requests, max_tokens = int(self.rpm * share), self.tpm * share
        if max_requests < 1 or tokens > max_tokens or len(self._day) >= int(self.rpd * share):
            return math.inf
        wait = max(0.0, self.cooldown_until - now)
        excess = len(self._minute) + 1 - max_requests  # this many of the oldest calls must age out first
        if excess > 0:
            wait = max(wait, self._minute[excess - 1].at + WINDOW_S - now)
        used = sum(r.tokens for r in self._minute)
        for r in self._minute:  # oldest first: their tokens free up as they age out of the window
            if used + tokens <= max_tokens:
                break
            used -= r.tokens
            wait = max(wait, r.at + WINDOW_S - now)
        return wait

    def reserve(self, tokens: int, now: float | None = None) -> Reservation:
        """Count a call before it is sent, so concurrent callers see the budget it will use."""
        now = time.monotonic() if now is None else now
        reservation = Reservation(now, tokens)
        self._minute.append(reservation)
        self._day.append(now)
        return reservation

    def on_rate_limited(self, retry_after: float | None, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.rate_limited += 1
        pause = min(MAX_COOLDOWN_S, DEFAULT_COOLDOWN_S if retry_after is None else retry_after)
        self.cooldown_until = max(self.cooldown_until, now + pause)

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now is None else now
        self._prune(now)
        return {"model": self.model, "rpm": [len(self._minute), self.rpm],
                "tpm": [sum(r.tokens for r in self._minute), self.tpm], "rpd": [len(self._day), self.rpd],
                "cooldown_s": round(max(0.0, self.cooldown_until - now), 1), "rate_limited": self.rate_limited}

    def describe(self) -> str:
        snap = self.snapshot()
        return f"{snap['tpm'][0]:,}/{self.tpm:,} tokens and {snap['rpm'][0]}/{self.rpm} requests in the last minute"


_quotas: dict[str, Quota] = {}
_cooldowns: dict[str, float] = {}  # generative model label → monotonic time it may be called again


def decision_quota() -> Quota:
    s = get_settings()
    if (quota := _quotas.get(s.decision_model)) is None:
        quota = _quotas[s.decision_model] = Quota(s.decision_model, s.decision_rpm, s.decision_tpm, s.decision_rpd)
    return quota


def cooling_down(label: str, now: float | None = None) -> float:
    """Seconds left on a generative model's 429 cooldown (0 when it can be called)."""
    now = time.monotonic() if now is None else now
    return max(0.0, _cooldowns.get(label, 0.0) - now)


def start_cooldown(label: str, retry_after: float | None, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    pause = min(MAX_COOLDOWN_S, DEFAULT_COOLDOWN_S if retry_after is None else retry_after)
    _cooldowns[label] = max(_cooldowns.get(label, 0.0), now + pause)


def status() -> dict[str, Any]:
    """Quota state for the observability drawer and /healthz."""
    now = time.monotonic()
    return {"tracked": [q.snapshot(now) for q in _quotas.values()],
            "cooling_down": {label: round(until - now, 1) for label, until in _cooldowns.items() if until > now}}


def _chain(exc: BaseException) -> list[BaseException]:
    out: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(out) < 5:  # SDK wrappers re-raise the provider error as the cause
        out.append(current)
        current = current.__cause__ or current.__context__
    return out


def is_rate_limit(exc: BaseException) -> bool:
    """A provider 429: Gemini ``RESOURCE_EXHAUSTED`` or Groq ``RateLimitError``, possibly wrapped by LangChain."""
    for e in _chain(exc):
        if getattr(e, "code", None) == 429 or getattr(e, "status_code", None) == 429:
            return True
        if type(e).__name__ == "RateLimitError" or "RESOURCE_EXHAUSTED" in str(e):
            return True
    return False


def _find(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        if key in node:
            return node[key]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            if (found := _find(item, key)) is not None:
                return found
    return None


def retry_after_s(exc: BaseException) -> float | None:
    """The provider's suggested wait: ``google.rpc.RetryInfo``, a Retry-After header, or "retry in Ns" text."""
    for e in _chain(exc):
        delay = _find(getattr(e, "details", None), "retryDelay")
        if isinstance(delay, str) and (m := re.fullmatch(r"\s*([\d.]+)s\s*", delay)):
            return float(m.group(1))
        headers = getattr(getattr(e, "response", None), "headers", None)
        if headers is not None:
            with contextlib.suppress(AttributeError, TypeError, ValueError):
                if (value := headers.get("retry-after")) is not None:
                    return float(value)
        if m := _RETRY_IN_RE.search(str(e)):
            return float(m.group(1))
    return None
