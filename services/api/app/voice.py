"""Live voice: the brain's own speech pipeline over Deepgram's streaming APIs.

    browser ⇄ WS /v1/voice/ws (this module) ⇄ Flux speech-to-text   wss://api.deepgram.com/v2/listen
                                             ⇄ Aura-2 text-to-speech wss://api.deepgram.com/v1/speak

* Audio: browser → 16 kHz linear16 → Flux; Aura → 24 kHz linear16 → browser.
* Flux ends a turn on meaning, not silence (``EndOfTurn``), streams the caller's words as they speak (``Update``),
  and says when they start talking (``StartOfTurn``), which drives barge-in.
* Every turn is answered by the brain alone, on the same thread as chat. There is deliberately no second LLM: an
  earlier version used Deepgram's Voice Agent, whose own LLM relayed turns in local dev. With its own context it
  invented caller turns ("My account number is AC123456") and once told a caller "Your contract renewal is being
  processed". Here the only words spoken are the brain's (plus a fixed hold message while tools run).
* Replies are spoken sentence by sentence as the brain streams them, one Aura flush per sentence, so the server
  knows how much of a reply the caller heard when they cut in.
* The Deepgram key never leaves the server.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .config import Settings, get_settings
from .llm.models import redact
from .turns import TurnRequest, TurnRunner

log = logging.getLogger(__name__)
STT_URL = "wss://api.deepgram.com/v2/listen"
TTS_URL = "wss://api.deepgram.com/v1/speak"
INPUT_RATE, OUTPUT_RATE = 16000, 24000
OUTPUT_BYTES_PER_S = OUTPUT_RATE * 2  # linear16 mono
MAX_CALLS_PER_IP = 2
FILLER = "One moment while I check that."
FALLBACK_REPLY = "Sorry, I'm having trouble right now. Could you say that again?"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_active_calls: Counter[str] = Counter()
_calls: dict[str, VoiceCall] = {}  # session_id → live call
# session_id → turns cut short because the caller kept talking: (thread message id or None, what they said)
_cut_short: defaultdict[str, list[tuple[str | None, str]]] = defaultdict(list)
_background: set[asyncio.Task[None]] = set()


def origin_allowed(origin: str | None, s: Settings, host: str | None = None) -> bool:
    """The page that opened the socket: one on our own host (the bundled UI), or a listed origin (dev)."""
    if origin is None:
        return False
    return urlsplit(origin).netloc == host or origin.rstrip("/") in s.cors_origins


def speakable(text: str) -> str:
    """A chat reply as something worth saying aloud: no citations, markdown, links or line breaks."""
    text = re.sub(r"\s*\[\d+\]", "", text)                                 # [1] citations
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)                    # [text](url) → text
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^\s*(?:[-*•]|\d+\.)\s+", "", text, flags=re.MULTILINE)  # list markers
    text = re.sub(r"\*\*|__|`|^#+\s*", "", text, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", text).strip()


def stt_url(s: Settings) -> str:
    query = {"model": s.deepgram_listen_model, "encoding": "linear16", "sample_rate": INPUT_RATE,
             "eot_threshold": s.deepgram_eot_threshold}
    return f"{STT_URL}?{urlencode(query)}"


def tts_url(s: Settings) -> str:
    return f"{TTS_URL}?{urlencode({'model': s.deepgram_tts_model, 'encoding': 'linear16', 'sample_rate': OUTPUT_RATE})}"


async def brain_turn(runner: TurnRunner, session_id: str, text: str) -> AsyncGenerator[dict[str, Any], None]:
    """One voice turn through the brain (same thread as chat).

    If the caller keeps talking before the reply starts, the turn is abandoned. It is removed from the thread and
    its words are folded into the next turn, so the brain answers everything the caller said, once.
    """
    cut = _cut_short.pop(session_id, [])
    earlier = " ".join(said for _, said in cut if said and said not in text)
    text = " ".join(t for t in (earlier, text) if t)
    message_id = f"msg_{uuid.uuid4().hex[:12]}"
    reply_id: str | None = None  # the UI message the browser is building for this turn
    finished = False
    try:
        await runner.remove_messages(session_id, [mid for mid, _ in cut if mid])
        request = TurnRequest(session_id=session_id, text=text, channel="voice", message_id=message_id)
        async with contextlib.aclosing(runner.run(request)) as parts:
            async for part in parts:
                if part.get("type") == "start":
                    reply_id = part.get("messageId")
                yield part
        finished = True
    finally:
        if not finished:
            _cut_short[session_id].extend([(mid, "") for mid, _ in cut if mid] + [(message_id, text)])
            _notify_cut_short(session_id, reply_id)


def _notify_cut_short(session_id: str, reply_id: str | None) -> None:
    """Let the browser drop the half-built reply and merge the caller's next words into the same bubble."""
    if (call := _calls.get(session_id)) is None:
        return
    with contextlib.suppress(RuntimeError):  # no running loop (interpreter shutdown)
        task = asyncio.get_running_loop().create_task(call.to_browser({"type": "cut_short", "message_id": reply_id}))
        _background.add(task)  # sent from a cancelled turn, so it can't be awaited here
        task.add_done_callback(_background.discard)


@dataclass
class Segment:
    """One flush of speech sent to Aura, and when the browser plays it (estimated from the audio sent)."""

    text: str
    kind: str  # reply · filler · greeting · mirror
    start: float | None = None
    end: float | None = None
    synthesized: bool = False


class VoiceCall:
    """One browser call: Flux hears the caller, the brain answers, Aura speaks."""

    def __init__(self, browser: WebSocket, stt: Any, tts: Any, runner: TurnRunner, session_id: str,
                 settings: Settings | None = None) -> None:
        self.browser, self.stt, self.tts, self.runner, self.session_id = browser, stt, tts, runner, session_id
        self.settings = settings or get_settings()
        self._send_lock = asyncio.Lock()
        self._tts_lock = asyncio.Lock()
        self._turn_lock = asyncio.Lock()
        self.turn: asyncio.Task[None] | None = None
        self.segments: list[Segment] = []  # speech sent to Aura for the current reply
        self.play_end = 0.0      # when the browser runs out of queued agent audio (monotonic, estimated)
        self.dropping = False    # discard audio from before a Clear until Aura confirms it
        self.muted = False       # the caller cut in: the rest of this reply is not spoken
        self.cut_in: tuple[str, str] | None = None  # (heard, cut-off sentence) to store once the turn ends
        self.live = ""           # the caller's words so far this turn
        self.heard_turn: Any = None  # Flux turn index already treated as the caller starting to talk
        self._tts_swapped = asyncio.Event()  # set when an idle-closed Aura socket has been replaced

    # ── plumbing ───────────────────────────────────────────────────────────

    async def to_browser(self, message: dict[str, Any] | bytes) -> None:
        async with self._send_lock:
            with contextlib.suppress(Exception):
                if isinstance(message, bytes):
                    await self.browser.send_bytes(message)
                else:
                    await self.browser.send_text(json.dumps(message, default=str))

    async def event(self, name: str, **data: Any) -> None:
        await self.to_browser({"type": "event", "event": {"type": name, **data}})

    async def tts_send(self, message: dict[str, Any]) -> None:
        async with self._tts_lock:
            try:
                await self.tts.send(json.dumps(message))
            except ConnectionClosed:  # Aura closed an idle socket: reconnect and resend
                auth = {"Authorization": f"Token {self.settings.deepgram_api_key}"}
                self.tts = await connect(tts_url(self.settings), max_size=None, open_timeout=10,
                                         additional_headers=auth)
                self._tts_swapped.set()
                await self.tts.send(json.dumps(message))

    async def browser_to_stt(self) -> None:
        while True:
            message = await self.browser.receive()
            if message["type"] == "websocket.disconnect":
                return
            if data := message.get("bytes"):
                await self.stt.send(data)

    async def stt_events(self) -> None:
        async for message in self.stt:
            if isinstance(message, str):
                await self.on_stt(json.loads(message))

    async def tts_events(self) -> None:
        while True:
            tts = self.tts
            with contextlib.suppress(ConnectionClosed):
                async for message in tts:
                    if isinstance(message, bytes):
                        await self.on_audio(message)
                    else:
                        await self.on_tts(json.loads(message))
            if self.tts is tts:  # closed: wait for tts_send to reconnect, then read the new socket
                await self._tts_swapped.wait()
            self._tts_swapped.clear()

    def cancel_all(self) -> None:
        if self.turn is not None:
            self.turn.cancel()

    # ── listening ──────────────────────────────────────────────────────────

    async def on_stt(self, event: dict[str, Any]) -> None:
        if event.get("type") != "TurnInfo":
            if event.get("type") == "Error":
                log.warning("voice %s: speech-to-text error %s", self.session_id[-8:], str(event)[:200])
            return
        kind, said = event.get("event"), str(event.get("transcript") or "").strip()
        if kind in ("StartOfTurn", "Update") and said:
            if self.heard_turn != event.get("turn_index"):
                self.heard_turn = event.get("turn_index")
                await self.caller_started()
            if said != self.live:
                self.live = said
                await self.event("UserTranscriptUpdate", content=said)
        elif kind == "EndOfTurn":
            self.live, self.heard_turn = "", None
            if said:
                log.info("voice %s user: %s", self.session_id[-8:], redact(said)[:300])
                await self.event("ConversationText", role="user", content=said)
                await self.event("EndOfTurn")
                self.turn = asyncio.create_task(self.run_turn(said))

    async def caller_started(self) -> None:
        """The caller started talking. Over a reply: stop speaking and keep the thread to what they heard. Before
        the reply began (thinking, or the hold message): they hadn't finished, so fold that turn into this one."""
        now = time.monotonic()
        await self.event("UserStartedSpeaking")
        reply = [s for s in self.segments if s.kind == "reply"]
        began = [s for s in reply if s.start is not None and s.start <= now]
        if now < self.play_end or any(not s.synthesized for s in self.segments):
            await self.stop_speaking()
        running = self.turn is not None and not self.turn.done()
        if not began:
            if running and self.turn is not None:
                self.turn.cancel()
            return
        unheard = [s for s in reply if s.start is None or s.start > now or (s.end or 0) > now]
        if not unheard and not running:
            return  # the whole reply had been heard
        cut_off = unheard[0].text if unheard else began[-1].text
        heard = " ".join(s.text for s in began)
        await self.to_browser({"type": "interrupted", "heard": heard})
        if running:
            self.muted, self.cut_in = True, (heard, cut_off)  # stored once the brain finishes writing the reply
        else:
            await self.store_heard(heard, cut_off)

    async def store_heard(self, heard: str, cut_off: str) -> None:
        with contextlib.suppress(Exception):
            await self.runner.mark_interrupted(self.session_id, heard, resume_from=cut_off)

    # ── speaking ───────────────────────────────────────────────────────────

    async def speak(self, text: str, kind: str = "reply") -> None:
        text = text.strip()
        if not text or (self.muted and kind in ("reply", "filler")):
            return
        self.segments.append(Segment(text, kind))
        log.info("voice %s agent (%s): %s", self.session_id[-8:], kind, redact(text)[:300])
        await self.event("ConversationText", role="assistant", content=text, kind=kind)
        await self.tts_send({"type": "Speak", "text": text})
        await self.tts_send({"type": "Flush"})  # one flush per sentence: its audio is attributable

    async def say(self, text: str) -> None:
        """Say something on the call that no voice turn produced: a reply the caller got by typing in chat."""
        await self.speak(text, "mirror")

    async def stop_speaking(self) -> None:
        self.dropping, self.play_end = True, time.monotonic()
        self.segments = [s for s in self.segments if s.start is not None]  # keep what began, for "heard"
        for s in self.segments:
            s.synthesized = True
        await self.tts_send({"type": "Clear"})

    async def on_audio(self, chunk: bytes) -> None:
        if self.dropping:
            return
        segment = next((s for s in self.segments if not s.synthesized), None)  # Aura answers in order
        start = max(time.monotonic(), self.play_end)  # the browser schedules each chunk right after the last
        self.play_end = start + len(chunk) / OUTPUT_BYTES_PER_S
        if segment is not None:
            segment.start = segment.start if segment.start is not None else start
            segment.end = self.play_end
        await self.to_browser(chunk)

    async def on_tts(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "Flushed":
            if segment := next((s for s in self.segments if not s.synthesized), None):
                segment.synthesized = True
            if all(s.synthesized for s in self.segments) and (self.turn is None or self.turn.done()):
                await self.event("AgentAudioDone")
        elif kind == "Cleared":
            self.dropping = False
        elif kind == "Warning":
            log.warning("voice %s: text-to-speech %s", self.session_id[-8:], str(event)[:200])

    # ── a turn ─────────────────────────────────────────────────────────────

    async def run_turn(self, text: str) -> None:
        """Answer one caller turn: stream the brain's parts to the browser and speak its reply as it is written."""
        async with self._turn_lock:
            self.segments, self.muted, self.cut_in = [], False, None
            buffer, spoke, held = "", False, False
            try:
                async with contextlib.aclosing(brain_turn(self.runner, self.session_id, text)) as parts:
                    async for part in parts:
                        await self.to_browser({"type": "part", "part": part})
                        if part.get("type") == "tool-input-available" and not (spoke or held):
                            held = True
                            await self.speak(FILLER, "filler")  # tools take a moment: say so
                        elif part.get("type") == "text-delta":
                            *sentences, buffer = _SENTENCE_END.split(buffer + part["delta"])
                            for sentence in sentences:
                                spoke = True
                                await self.speak(sentence)
            except Exception:
                log.exception("voice turn failed")
            if buffer.strip():
                spoke = True
                await self.speak(buffer)
            if not spoke:
                await self.speak(FALLBACK_REPLY)
        if self.cut_in is not None:  # the caller talked over this reply while it was still being written
            await self.store_heard(*self.cut_in)
            self.cut_in = None


async def voice_socket(ws: WebSocket, session_id: str, runner: TurnRunner) -> None:
    s = get_settings()
    client_ip = ws.client.host if ws.client else "unknown"
    if not origin_allowed(ws.headers.get("origin"), s, ws.headers.get("host")):
        await ws.close(code=1008, reason="origin not allowed")
        return
    if not (8 <= len(session_id) <= 80) or not session_id.replace("_", "").replace("-", "").isalnum():
        await ws.close(code=1008, reason="invalid session")
        return
    await ws.accept()
    if not s.deepgram_api_key:
        await ws.send_text(json.dumps({"type": "status", "status": "unconfigured"}))
        await ws.close(code=1011)
        return
    if _active_calls[client_ip] >= MAX_CALLS_PER_IP:
        await ws.send_text(json.dumps({"type": "status", "status": "busy"}))
        await ws.close(code=1013)
        return
    _active_calls[client_ip] += 1
    started = time.monotonic()
    call: VoiceCall | None = None
    headers = {"Authorization": f"Token {s.deepgram_api_key}"}
    try:
        async with connect(stt_url(s), additional_headers=headers, open_timeout=10, max_size=None) as stt, \
                connect(tts_url(s), additional_headers=headers, open_timeout=10, max_size=None) as tts:
            call = VoiceCall(ws, stt, tts, runner, session_id, s)
            _calls[session_id] = call
            greeting_parts = [part async for part in runner.greeting(session_id)]
            greeting = "".join(p["delta"] for p in greeting_parts if p["type"] == "text-delta").strip()
            await call.to_browser({"type": "status", "status": "connected", "mode": "pipeline",
                                   "max_seconds": s.voice_max_seconds})
            for part in greeting_parts:  # show the spoken greeting in the conversation
                await call.to_browser({"type": "part", "part": part})
            await call.speak(greeting, "greeting")
            pumps = [asyncio.create_task(call.browser_to_stt()), asyncio.create_task(call.stt_events()),
                     asyncio.create_task(call.tts_events())]
            remaining = max(1.0, s.voice_max_seconds - (time.monotonic() - started))
            done, pending = await asyncio.wait(pumps, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            call.cancel_all()
            if not done:
                await call.to_browser({"type": "status", "status": "time_limit"})
            with contextlib.suppress(Exception):
                await stt.send(json.dumps({"type": "CloseStream"}))
    except (WebSocketDisconnect, ConnectionClosed):
        pass
    except Exception as exc:
        log.exception("voice session failed")
        with contextlib.suppress(Exception):
            await ws.send_text(json.dumps({"type": "status", "status": "error", "detail": str(exc)[:200]}))
    finally:
        _active_calls[client_ip] -= 1
        if call is not None and _calls.get(session_id) is call:
            del _calls[session_id]
        if call is not None:
            with contextlib.suppress(Exception):
                await call.tts.close()  # a socket reopened after an idle close isn't owned by the `async with`
        with contextlib.suppress(Exception):
            await ws.close()


async def mirror_to_call(session_id: str, parts: AsyncGenerator[dict[str, Any], None]
                         ) -> AsyncGenerator[dict[str, Any], None]:
    """A chat turn during a live call: say the reply on the call too, so voice and chat stay one conversation."""
    chunks: list[str] = []
    async with contextlib.aclosing(parts) as stream:
        async for part in stream:
            if part.get("type") == "text-delta":
                chunks.append(part["delta"])
            yield part
    if (call := _calls.get(session_id)) is not None and (text := speakable("".join(chunks))):
        with contextlib.suppress(Exception):
            await call.say(text)
