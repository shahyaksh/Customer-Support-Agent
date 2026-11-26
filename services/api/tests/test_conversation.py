"""Conversational turns: thanks, ok, "no, that's it", yes to an offer, stray words, follow-ups and barge-in.

These replies answer the conversation rather than ask something, so they must never run tools (which would
trigger the spoken hold message) or open a ticket by themselves.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.llm.decisions import Judgment, Support, heuristic_judge
from app.turns import TurnRequest
from tests.test_agent_flows import RETRIEVALS, make_runner, of_type, text_of, tool_names, turn


async def voice_turn(runner: Any, session: str, text: str) -> list[dict]:
    request = TurnRequest(session_id=session, text=text, channel="voice", message_id=f"m_{len(text)}_{id(text)}")
    return [part async for part in runner.run(request)]


async def offering_answer(messages: list[Any], flags: Any, channel: str) -> AsyncIterator[str]:
    yield "Our policies don't cover that. Would you like me to connect you with a human agent?"


async def three_sentences(messages: list[Any], flags: Any, channel: str) -> AsyncIterator[str]:
    yield "Free costs nothing for three seats. Pro is forty-nine dollars per seat. Enterprise is a custom contract."


async def unanswerable(question: str, sources: list[str], **_: Any) -> Support:
    return Support(answerable=0.1, supported=None, contradicts=None)


async def low_score_retrieve(query: str, **kwargs: Any) -> Any:
    from tests.test_agent_flows import fake_retrieve

    return await fake_retrieve(query, score=0.01, **kwargs)


async def test_ok_after_an_answer_runs_no_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-ack-1"
    await turn(runner, sid, "What plans do you offer?")
    parts = await turn(runner, sid, "ok")
    assert not tool_names(parts) and "anything else" in text_of(parts).lower()
    again = await turn(runner, sid, "okay")
    assert not tool_names(again) and "anything else" not in text_of(again).lower()  # no nagging


async def test_thanks_and_closings_are_answered_politely(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-close-1"
    await turn(runner, sid, "What plans do you offer?")
    assert "welcome" in text_of(await turn(runner, sid, "thanks")).lower()
    closing = await turn(runner, sid, "No, that's it.")
    assert not tool_names(closing) and "have a great day" in text_of(closing)


async def test_yes_to_an_offered_human_opens_the_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch, answer=offering_answer), "conv-offer-1"
    await turn(runner, sid, "Do you sign BAAs for on-prem deployments?")
    parts = await turn(runner, sid, "yes please")
    assert tool_names(parts) == ["create_handoff_ticket"]
    assert of_type(parts, "data-escalation")[0]["data"]["reason"] == "customer_requested_human"


async def test_no_to_an_offered_human_just_moves_on(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch, answer=offering_answer), "conv-offer-2"
    await turn(runner, sid, "Do you sign BAAs for on-prem deployments?")
    parts = await turn(runner, sid, "no thanks")
    assert not tool_names(parts) and not of_type(parts, "data-escalation")


async def test_short_follow_up_is_searched_with_the_previous_question(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-followup-1"
    RETRIEVALS.clear()
    await turn(runner, sid, "Can you tell me more about the plans?")
    await turn(runner, sid, "the forty nine dollar one")
    assert RETRIEVALS[-1]["query"] == "the forty nine dollar one"
    assert RETRIEVALS[-1]["context"] == "Can you tell me more about the plans?"


async def test_unclear_short_message_gets_a_question_not_a_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.tools as tools_module

    runner, sid = make_runner(monkeypatch, support=unanswerable), "conv-clarify-1"
    monkeypatch.setattr(tools_module, "retrieve", low_score_retrieve)
    parts = await turn(runner, sid, "the forty nine")
    assert "create_handoff_ticket" not in tool_names(parts) and not of_type(parts, "data-escalation")
    clear = await turn(runner, sid, "Do you sign business associate agreements for on-prem deployments?")
    assert "create_handoff_ticket" in tool_names(clear)  # a clear question we can't answer still escalates


async def test_a_stray_word_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    async def judge(text: str, context: str, **_: Any) -> Judgment:
        j = heuristic_judge(text, pending_action=False)
        j.source, j.intent, j.intent_p, j.user_act_p = "decision-1", "other", {"other": 0.9}, {"question": 0.64}
        return j

    runner, sid = make_runner(monkeypatch, judge=judge), "conv-unclear-1"
    parts = await turn(runner, sid, "WhatsApp")
    assert not tool_names(parts) and "didn't quite get that" in text_of(parts)


async def test_ok_over_the_agent_resumes_the_cut_off_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch, answer=three_sentences), "conv-resume-1"
    await voice_turn(runner, sid, "What plans do you offer?")
    assert await runner.mark_interrupted(sid, "Free costs nothing for three seats. Pro is forty",
                                         resume_from="Pro is forty-nine dollars per seat.")
    parts = await voice_turn(runner, sid, "ok")
    assert not tool_names(parts)
    assert text_of(parts) == "Pro is forty-nine dollars per seat. Enterprise is a custom contract."


async def test_ok_over_a_proposal_is_not_consent(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-consent-1"
    await voice_turn(runner, sid, "Can I get a refund for this month? My account is AC-2088 and my code is 615032")
    assert (await runner.snapshot(sid))["pending_confirm"]
    await runner.mark_interrupted(sid, "Hi Bob. I can refund")  # the caller talks over the proposal
    parts = await voice_turn(runner, sid, "ok")
    assert "Just to confirm" in text_of(parts) and not tool_names(parts)
    assert (await runner.snapshot(sid))["pending_confirm"]  # still waiting for a real yes
    assert tool_names(await voice_turn(runner, sid, "yes, go ahead")) == ["execute_action"]


async def test_reconnecting_replaces_the_greeting(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-greet-1"
    await turn(runner, sid, "What plans do you offer?")
    for _ in range(3):
        _ = [p async for p in runner.greeting(sid)]
    roles = [(m["role"], m["text"][:10]) for m in (await runner.snapshot(sid))["messages"]]
    assert sum(1 for _, t in roles if t.startswith("Hi, this")) == 1


async def test_voice_messages_keep_their_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-channel-1"
    await voice_turn(runner, sid, "What plans do you offer?")
    user = next(m for m in (await runner.snapshot(sid))["messages"] if m["role"] == "user")
    assert user["channel"] == "voice"


async def test_one_ticket_per_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-ticket-1"
    await turn(runner, sid, "My account is AC-2088 and my code is 615032")
    first = await turn(runner, sid, "Our service is down. Can a human contact me immediately?")
    ticket = of_type(first, "data-escalation")[0]["data"]
    assert tool_names(first) == ["create_handoff_ticket"] and ticket["priority"] == "high"  # Pro + urgent
    again = await turn(runner, sid, "Can a person call me back?")
    assert tool_names(again) == ["update_handoff_ticket"]  # no second ticket
    assert of_type(again, "data-escalation")[0]["data"]["ticket_id"] == ticket["ticket_id"]
    assert "already with our team" in text_of(again)


async def test_asking_for_urgency_raises_the_ticket(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-ticket-2"
    await turn(runner, sid, "My account is AC-2088 and my code is 615032")
    first = await turn(runner, sid, "I'd like to talk to a human agent please")
    assert of_type(first, "data-escalation")[0]["data"]["priority"] == "normal"
    raised = await turn(runner, sid, "Can the agent call me? The priority must be high.")
    assert of_type(raised, "data-escalation")[0]["data"]["priority"] == "high"
    assert "raised ticket" in text_of(raised)


def test_ticket_priority_follows_plan_and_severity() -> None:
    from app.policy_rules import ticket_priority

    assert ticket_priority("enterprise", True) == ("high", "within 1 hour")
    assert ticket_priority("enterprise", False) == ("normal", "within 4 hours")
    assert ticket_priority("pro", True)[0] == "high" and "24 hours" in ticket_priority("pro", True)[1]
    assert ticket_priority(None, True) == ("normal", "by email within 2 business days")


async def test_a_question_during_a_proposal_is_not_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "conv-pending-q-1"
    await turn(runner, sid, "Can I get a refund for this month? My account is AC-2088 and my code is 615032")
    parts = await turn(runner, sid, "Did you get it?")
    assert "haven't made any changes" not in text_of(parts) and "execute_action" not in tool_names(parts)


def test_judge_sees_recent_turns_with_their_channel() -> None:
    from langchain_core.messages import AIMessage, HumanMessage

    from app.agent.graph import _context

    state: Any = {"messages": [
        HumanMessage(content="My account is AC-1042 and my code is 427199", additional_kwargs={"channel": "chat"}),
        AIMessage(content="Hi Carol. Shall I schedule the callback?", additional_kwargs={"channel": "chat"}),
        HumanMessage(content="Did you get it?", additional_kwargs={"channel": "voice"})]}
    context = _context(state, current="Did you get it?")
    assert "- customer (chat): My account is AC-1042 and my code is ••••••" in context  # codes masked
    assert "- assistant (chat): Hi Carol. Shall I schedule the callback?" in context
    assert "Did you get it?" not in context  # the current message is judged separately


async def test_voice_turns_wait_less_for_a_slow_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    async def judge(text: str, context: str, *, pending_action: bool, timeout_s: float = 6.0, **_: Any) -> Judgment:
        seen.append(timeout_s)
        j = heuristic_judge(text, pending_action=pending_action)
        j.source = "decision-1"
        return j

    runner = make_runner(monkeypatch, judge=judge)
    await turn(runner, "conv-timeout-chat", "What plans do you offer?")
    await voice_turn(runner, "conv-timeout-voice", "What plans do you offer?")
    assert seen == [6.0, 2.5]
