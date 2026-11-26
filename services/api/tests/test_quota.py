"""Free-tier quota: route around Decision 1's limits instead of spending calls on certain 429s."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors

from app.config import get_settings
from app.llm import decisions, models, quota
from app.llm.models import ModelRef, SimulatedRateLimitError
from app.llm.quota import Quota, is_rate_limit, retry_after_s

GEMINI_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                        "message": "You exceeded your current quota. Please retry in 17.4s.",
                        "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                            {"quotaMetric": "generativelanguage.googleapis.com/input_token_count"}]},
                            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17s"}]}}


def test_tokens_free_up_as_calls_age_out_of_the_minute() -> None:
    q = Quota("m", rpm=200, tpm=1000, rpd=10_000)
    q.reserve(600, now=0.0)
    q.reserve(300, now=10.0)
    assert q.delay_for(100, now=20.0) == 0  # exactly fills the budget
    assert q.delay_for(200, now=20.0) == 40.0  # the t=0 call must age out first
    assert q.delay_for(800, now=20.0) == 50.0  # both must age out
    assert math.isinf(q.delay_for(1001, now=20.0))  # bigger than the whole budget


def test_lower_priority_calls_leave_headroom() -> None:
    q = Quota("m", rpm=200, tpm=1000, rpd=10_000)
    q.reserve(650, now=0.0)
    assert q.delay_for(100, share=0.9, now=1.0) == 0  # a turn judgment still fits
    assert q.delay_for(100, share=0.7, now=1.0) == 59.0  # a grounding check yields


def test_request_limits_and_429_cooldown() -> None:
    q = Quota("m", rpm=2, tpm=10_000, rpd=3)
    q.reserve(10, now=0.0)
    q.reserve(10, now=5.0)
    assert q.delay_for(10, now=6.0) == 54.0  # RPM: wait for the oldest call
    q.reserve(10, now=61.0)
    assert math.isinf(q.delay_for(10, now=62.0))  # RPD spent
    fresh = Quota("m", rpm=200, tpm=50_000, rpd=10_000)
    fresh.on_rate_limited(17.0, now=0.0)
    assert fresh.delay_for(10, now=5.0) == 12.0 and fresh.snapshot(now=5.0)["rate_limited"] == 1


def test_gemini_429_is_recognised_with_its_retry_delay() -> None:
    exc = genai_errors.ClientError(429, GEMINI_429)
    assert is_rate_limit(exc) and retry_after_s(exc) == 17.0
    wrapped = RuntimeError("model call failed")
    wrapped.__cause__ = exc  # LangChain wrappers re-raise the SDK error as the cause
    assert is_rate_limit(wrapped) and retry_after_s(wrapped) == 17.0
    assert not is_rate_limit(TimeoutError("slow")) and retry_after_s(TimeoutError("slow")) is None
    assert not is_rate_limit(genai_errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT"}}))


class FakeDecisions:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls, self.error = 0, error

    async def create(self, **_: Any) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        raise AssertionError("budget should have kept this call from being sent")


@pytest.fixture
def fresh_quota(monkeypatch: pytest.MonkeyPatch) -> Quota:
    s = get_settings()
    q = Quota(s.decision_model, s.decision_rpm, s.decision_tpm, s.decision_rpd)
    monkeypatch.setitem(quota._quotas, s.decision_model, q)

    async def classifier_down(*_: Any, **__: Any) -> Any:
        raise RuntimeError("LLM classifier unavailable too")

    monkeypatch.setattr(decisions, "_llm_fallback_judge", classifier_down)
    return q


async def test_spent_budget_degrades_without_calling_decision_1(monkeypatch: pytest.MonkeyPatch,
                                                                 fresh_quota: Quota) -> None:
    fake = FakeDecisions()
    monkeypatch.setattr(decisions, "_get_client", lambda: SimpleNamespace(aio=SimpleNamespace(decisions=fake)))
    fresh_quota.reserve(49_500, now=time.monotonic())  # someone used the minute's tokens
    judgment = await decisions.judge_turn("What plans do you offer?", "Verified customer: none", pending_action=False)
    assert judgment.source == "heuristic" and fake.calls == 0
    support = await decisions.check_support("What plans do you offer?", ["Pro is $49 per seat."])
    assert support.answerable is None and support.source == "quota" and fake.calls == 0


async def test_a_real_429_pauses_decision_1_for_the_suggested_delay(monkeypatch: pytest.MonkeyPatch,
                                                                      fresh_quota: Quota) -> None:
    fake = FakeDecisions(error=genai_errors.ClientError(429, GEMINI_429))
    monkeypatch.setattr(decisions, "_get_client", lambda: SimpleNamespace(aio=SimpleNamespace(decisions=fake)))
    for _ in range(3):
        judgment = await decisions.judge_turn("Hi", "Verified customer: none", pending_action=False)
        assert judgment.source == "heuristic"
    assert fake.calls == 1 and 16 < fresh_quota.snapshot()["cooldown_s"] <= 17


def test_only_real_429s_cool_a_generative_model_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "_cooldowns", {})
    chaos, real = ModelRef("gemini", "chaos-model"), ModelRef("gemini", "busy-model")
    models._emit_fallback(chaos, None, SimulatedRateLimitError("429 Too Many Requests (chaos)"), "planner")
    models._emit_fallback(real, None, genai_errors.ClientError(429, GEMINI_429), "planner")
    assert quota.cooling_down(chaos.label) == 0  # chaos is per session: it must not slow other users down
    assert 16 < quota.cooling_down(real.label) <= 17
