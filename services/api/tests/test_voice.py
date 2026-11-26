"""The voice pipeline: Flux events in, the brain's reply spoken through Aura, barge-in and cut-short turns."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app import voice
from app.config import Settings
from app.turns import TurnRequest
from tests.test_agent_flows import make_runner, turn

S = Settings(allowed_origins="http://localhost:3000", deepgram_api_key="dg-test")
REPLY = "Free costs nothing for three seats. Pro is forty-nine dollars per seat. Enterprise is a custom contract."


class FakeSocket:
    """Stands in for the browser (send_text/send_bytes) and Aura (send)."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay, self.sent = delay, []  # type: ignore[var-annotated]

    async def send_text(self, text: str) -> None:
        await asyncio.sleep(self.delay)  # a slow network makes a turn long enough to interrupt
        self.sent.append(json.loads(text))

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self) -> None:
        return None


async def three_sentences(messages: list[Any], flags: Any, channel: str) -> AsyncIterator[str]:
    yield REPLY


def make_call(runner: Any, sid: str, delay: float = 0.0) -> tuple[voice.VoiceCall, FakeSocket, FakeSocket]:
    browser, tts = FakeSocket(delay), FakeSocket()
    return voice.VoiceCall(browser, None, tts, runner, sid, S), browser, tts  # type: ignore[arg-type]


def end_of_turn(said: str, index: int = 0) -> dict[str, Any]:
    return {"type": "TurnInfo", "event": "EndOfTurn", "transcript": said, "turn_index": index}


def start_of_turn(said: str, index: int) -> dict[str, Any]:
    return {"type": "TurnInfo", "event": "StartOfTurn", "transcript": said, "turn_index": index}


def spoken(tts: FakeSocket) -> list[str]:
    return [m["text"] for m in tts.sent if m["type"] == "Speak"]


def test_chat_text_is_made_speakable() -> None:
    text = ("Hi Carol,\n\nRenewals are handled by **Jordan Lee** [1]. I can set up a callback on **Friday** [1].\n"
            "- See [the guide](https://acme.example/renew)")
    assert voice.speakable(text) == ("Hi Carol, Renewals are handled by Jordan Lee. I can set up a callback on Friday. "
                                     "See the guide")


def test_origin_check() -> None:
    assert voice.origin_allowed("http://localhost:3000", S)  # the dev UI, listed in ALLOWED_ORIGINS
    assert voice.origin_allowed("https://support-agent-123.a.run.app", S, "support-agent-123.a.run.app")  # same origin
    assert not voice.origin_allowed("https://evil.example", S, "support-agent-123.a.run.app")
    assert not voice.origin_allowed(None, S)


def test_deepgram_endpoints() -> None:
    assert voice.stt_url(S) == ("wss://api.deepgram.com/v2/listen?model=flux-general-en&encoding=linear16"
                                "&sample_rate=16000&eot_threshold=0.7")
    assert voice.tts_url(S) == ("wss://api.deepgram.com/v1/speak?model=aura-2-thalia-en&encoding=linear16"
                                "&sample_rate=24000")


async def test_a_turn_is_spoken_sentence_by_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = make_runner(monkeypatch, answer=three_sentences)
    call, browser, tts = make_call(runner, "s_pipe_speak_01")
    await call.on_stt({"type": "TurnInfo", "event": "Update", "transcript": "What plans", "turn_index": 0})
    await call.on_stt(end_of_turn("What plans do you offer?"))
    assert call.turn is not None
    await call.turn
    assert spoken(tts) == [voice.FILLER, "Free costs nothing for three seats.", "Pro is forty-nine dollars per seat.",
                           "Enterprise is a custom contract."]  # the hold message covers the policy search
    assert [m["type"] for m in tts.sent].count("Flush") == 4  # one flush per sentence
    events = [m["event"] for m in browser.sent if m.get("type") == "event"]
    assert {"type": "UserTranscriptUpdate", "content": "What plans"} in events  # live captions
    assert any(m.get("type") == "part" and m["part"]["type"] == "tool-input-available" for m in browser.sent)


async def test_talking_on_before_the_reply_folds_both_into_one_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "s_pipe_fold_001"
    call, browser, _ = make_call(runner, sid, delay=0.01)
    monkeypatch.setitem(voice._calls, sid, call)
    await call.on_stt(end_of_turn("Are we owed service credits?"))
    first = call.turn
    assert first is not None
    await asyncio.sleep(0.05)  # the brain is mid-turn and nothing has been said yet…
    await call.on_stt(start_of_turn("My account", 1))  # …when the caller carries on
    with pytest.raises(asyncio.CancelledError):
        await first
    await asyncio.sleep(0.05)
    assert any(m.get("type") == "cut_short" for m in browser.sent)  # the browser drops the half-built reply
    await call.on_stt(end_of_turn("My account is AC-1042 and my code is 427199", 1))
    assert call.turn is not None
    await call.turn
    said = [m["text"] for m in (await runner.snapshot(sid))["messages"] if m["role"] == "user"]
    assert said == ["Are we owed service credits? My account is AC-1042 and my code is 427199"]
    assert (await runner.snapshot(sid))["customer"]["name"] == "Carol Nguyen"


async def test_barge_in_keeps_what_was_heard_and_ok_resumes(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch, answer=three_sentences), "s_pipe_barge_01"
    call, browser, tts = make_call(runner, sid)
    await call.on_stt(end_of_turn("What plans do you offer?"))
    assert call.turn is not None
    await call.turn
    now = time.monotonic()
    timings = [(-3, -2), (-2, -1), (-1, 1), (1, 2)]  # hold message, sentence 1 played, 2 cut off, 3 queued
    for segment, (a, b) in zip(call.segments, timings, strict=True):
        segment.start, segment.end, segment.synthesized = now + a, now + b, True
    call.play_end = now + 2
    await call.on_stt(start_of_turn("ok", 1))
    assert tts.sent[-1] == {"type": "Clear"}  # speech stops at once
    heard = "Free costs nothing for three seats. Pro is forty-nine dollars per seat."
    assert {"type": "interrupted", "heard": heard} in browser.sent
    reply = next(m for m in (await runner.snapshot(sid))["messages"] if m["role"] == "assistant")
    assert reply["interrupted"] and reply["text"] == heard
    await call.on_tts({"type": "Cleared"})
    await call.on_stt(end_of_turn("ok", 1))
    assert call.turn is not None
    await call.turn
    assert spoken(tts)[-2:] == ["Pro is forty-nine dollars per seat.", "Enterprise is a custom contract."]


async def test_a_fully_heard_reply_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch, answer=three_sentences), "s_pipe_heard_01"
    call, browser, tts = make_call(runner, sid)
    await call.on_stt(end_of_turn("What plans do you offer?"))
    assert call.turn is not None
    await call.turn
    now = time.monotonic()
    for i, segment in enumerate(call.segments):
        segment.start, segment.end, segment.synthesized = now - 8 + i, now - 7 + i, True
    call.play_end = now - 4
    await call.on_stt(start_of_turn("Thanks", 1))
    assert not any(m.get("type") == "interrupted" for m in browser.sent)
    assert not any(m.get("type") == "Clear" for m in tts.sent)


async def test_chat_reply_is_spoken_on_a_live_call(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "s_mirror_chat_01"
    call, _, tts = make_call(runner, sid)
    monkeypatch.setitem(voice._calls, sid, call)
    request = TurnRequest(session_id=sid, text="What plans do you offer?", channel="chat", message_id="m_chat_1")
    parts = [p async for p in voice.mirror_to_call(sid, runner.run(request))]
    reply = "".join(p["delta"] for p in parts if p["type"] == "text-delta")
    assert spoken(tts) == [voice.speakable(reply)]  # the call hears what the chat shows
    assert call.segments[-1].kind == "mirror"  # never truncated by a barge-in: it's on screen in full


async def test_no_call_no_mirror(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "s_mirror_none_01"
    request = TurnRequest(session_id=sid, text="What plans do you offer?", channel="chat", message_id="m_chat_2")
    assert [p async for p in voice.mirror_to_call(sid, runner.run(request))][-1]["type"] == "finish"


async def test_cut_short_turn_is_removed_with_the_reply_nobody_heard(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, sid = make_runner(monkeypatch), "s_remove_turn_01"
    await turn(runner, sid, "What plans do you offer?")
    request = TurnRequest(session_id=sid, text="Are we owed service credits?", channel="voice", message_id="m_cut")
    assert [p async for p in runner.run(request)]
    await runner.remove_messages(sid, ["m_cut"])
    messages = (await runner.snapshot(sid))["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == "What plans do you offer?"
