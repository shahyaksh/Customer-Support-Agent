"""Turn runner: the single entry point for chat (SSE) and voice (Deepgram Voice Agent) turns.

Responsibilities: per-session locking, per-turn tracing, resuming human-in-the-loop confirmations
(button, typed or spoken), mapping LangGraph v2 stream chunks to AI SDK UI parts, persisting traces.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langgraph.types import Command
from psycopg.types.json import Jsonb

from .agent.graph import Deps, _context, history_for_ui, is_backchannel
from .agent.state import PER_TURN_RESET, AgentState
from .agent.templates import chunked, greeting, render
from .config import get_settings
from .db import get_pool
from .llm.decisions import DECISION_TIMEOUT_S, VOICE_DECISION_TIMEOUT_S
from .llm.quota import status as quota_status
from .obs import events
from .obs.tracer import Trace, current_trace
from .resilience import get_flags, load_flags

log = logging.getLogger(__name__)

STEP_LABELS = {
    "decide": "Understanding your request",
    "verify": "Verifying identity",
    "plan": "Planning next steps",
    "execute": "Running tools",
    "assess": "Checking policy and eligibility",
    "confirm": "Waiting for your confirmation",
    "escalate": "Handing off to a human agent",
    "respond": "Writing the answer",
}


@dataclass
class TurnRequest:
    session_id: str
    text: str
    channel: str  # "chat" | "voice"
    message_id: str
    resume: dict[str, Any] | None = None


class TurnRunner:
    def __init__(self, graph: Any, deps: Deps) -> None:
        self.graph = graph
        self.deps = deps
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._memory_traces: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
        self._talked_over: set[str] = set()  # sessions whose caller spoke over a pending proposal

    def config(self, session_id: str, message_id: str | None = None) -> dict[str, Any]:
        return {"configurable": {"thread_id": session_id, "deps": self.deps, "message_id": message_id},
                "recursion_limit": 40}

    async def run(self, req: TurnRequest) -> AsyncGenerator[dict[str, Any], None]:
        """Stream one turn as UI parts. Consumers should close it with ``contextlib.aclosing`` so a cancelled turn
        (client gone, caller barged in) releases the session lock and its graph run immediately."""
        lock = self._locks[req.session_id]
        if lock.locked():
            yield events.error("I'm still working on your previous message; one moment.")
            return
        async with lock:
            await load_flags(req.session_id)  # Chaos-menu flags may have been set on another instance
            turn_id = f"turn_{uuid.uuid4().hex[:12]}"
            message_id = f"msg_{uuid.uuid4().hex[:12]}"
            trace = Trace(turn_id=turn_id, session_id=req.session_id, channel=req.channel)
            token = current_trace.set(trace)
            status = "stop"
            try:
                yield events.start(message_id, {"turn_id": turn_id, "channel": req.channel,
                                                "session_id": req.session_id})
                async with contextlib.aclosing(self._parts(req, self.config(req.session_id, message_id), trace,
                                                           turn_id)) as parts:
                    async for part in parts:
                        yield part
            except Exception:
                log.exception("turn %s failed", turn_id)
                status = "error"
                yield events.error("Something went wrong on our side. Please try again in a moment.")
            finally:
                # A generator abandoned by its consumer is finalized from another task, where the token is foreign.
                with contextlib.suppress(ValueError):
                    current_trace.reset(token)
            for span_record in trace.drain():
                yield events.data("span", span_record, transient=True)
            totals = trace.totals()
            await self._persist(trace, totals)
            yield events.finish({"turn_id": turn_id, "channel": req.channel, "usage": totals,
                                 "quota": quota_status()}, reason=status)

    async def _parts(self, req: TurnRequest, config: dict[str, Any], trace: Trace,
                     turn_id: str) -> AsyncGenerator[dict[str, Any], None]:
        snapshot = await self.graph.aget_state(config)
        pending = list(getattr(snapshot, "interrupts", ()) or [])
        said = HumanMessage(content=req.text, id=req.message_id, additional_kwargs={"channel": req.channel})
        turn_input = {"messages": [said], "channel": req.channel, "turn_id": turn_id, **PER_TURN_RESET}
        update = {"channel": req.channel, "turn_id": turn_id}
        resume_meta = {"text": req.text or None, "message_id": req.message_id}

        graph_input: Any = turn_input
        if pending:
            if req.resume is not None:
                approved = bool(req.resume.get("approved"))
                resume_meta["text"] = req.text or ("Yes, please go ahead." if approved else "No, please don't do that.")
                graph_input = Command(resume={"approved": approved, **resume_meta}, update=update)
            else:
                verdict = await self._interpret_confirmation(req, snapshot.values)
                if verdict == "reask":  # neither yes nor no: keep the proposal and ask again (graph stays paused)
                    part_id = f"txt_{uuid.uuid4().hex[:8]}"
                    yield events.text_start(part_id)
                    for piece in chunked(render("reask", cast(AgentState, snapshot.values), req.channel)):
                        yield events.text_delta(part_id, piece)
                    yield events.text_end(part_id)
                    return
                if verdict in ("approve", "decline"):
                    graph_input = Command(resume={"approved": verdict == "approve", **resume_meta}, update=update)
                else:  # a new request supersedes the pending proposal
                    superseded = Command(resume={"approved": False, "superseded": True})
                    async with contextlib.aclosing(self._stream(superseded, config, trace)) as stream:
                        async for part in stream:
                            yield part
        elif not req.text:
            yield events.error("There's nothing waiting for confirmation.")
            return
        async with contextlib.aclosing(self._stream(graph_input, config, trace)) as stream:
            async for part in stream:
                yield part

    async def _interpret_confirmation(self, req: TurnRequest, values: dict[str, Any]) -> str:
        """approve · decline · reask (neither, or an "ok" said over the proposal) · new_request (supersedes it)."""
        s = get_settings()
        talked_over = req.session_id in self._talked_over
        self._talked_over.discard(req.session_id)
        j = await self.deps.judge(req.text, _context(cast(AgentState, values)), pending_action=True,
                                  force_fallback=get_flags(req.session_id).decision_down,
                                  timeout_s=VOICE_DECISION_TIMEOUT_S if req.channel == "voice" else DECISION_TIMEOUT_S)
        approves = j.approves if j.approves is not None else 0.5
        if j.user_act == "confirms" or approves >= s.tau_approve:
            # "ok" over the proposal is listening, not consent to an action the caller didn't fully hear
            return "reask" if talked_over and is_backchannel(req.text) else "approve"
        if j.user_act in ("declines", "done"):  # only a real "no": a question ("did you get it?") isn't one
            return "decline"
        if j.user_act in ("acknowledges", "unclear"):
            return "reask"
        return "new_request"  # answered as a new turn; a still-relevant action is proposed again

    async def _stream(self, graph_input: Any, config: dict[str, Any],
                      trace: Trace) -> AsyncGenerator[dict[str, Any], None]:
        async with contextlib.aclosing(self.graph.astream(graph_input, config, version="v2",
                                                          stream_mode=["tasks", "custom", "updates"])) as chunks:
            async for chunk in chunks:
                for part in self._map(chunk):
                    yield part
                for span_record in trace.drain():
                    yield events.data("span", span_record, transient=True)

    @staticmethod
    def _map(chunk: dict[str, Any]) -> list[dict[str, Any]]:
        """LangGraph v2 stream chunk → AI SDK UI parts."""
        kind, data = chunk["type"], chunk["data"]
        out: list[dict[str, Any]] = []
        if kind == "tasks":
            label = STEP_LABELS.get(data.get("name"))
            if label:
                if "triggers" in data:
                    status = "running"
                elif data.get("error"):
                    status = "error"
                elif data.get("interrupts"):
                    status = "waiting"
                else:
                    status = "done"
                out.append(events.data("step", {"node": data["name"], "label": label, "status": status},
                                       part_id=f"step-{data['id']}"))
        elif kind == "custom":
            out.append(data)
        elif kind == "updates" and "__interrupt__" in data:
            out.extend(events.data("confirm", {**item.value, "interrupt_id": item.id})
                       for item in data["__interrupt__"])
        return out

    # ── voice helpers ──────────────────────────────────────────────────────

    async def greeting(self, session_id: str) -> AsyncGenerator[dict[str, Any], None]:
        config = self.config(session_id)
        snapshot = await self.graph.aget_state(config)
        text = greeting(snapshot.values or {})
        messages = (snapshot.values or {}).get("messages") or []
        last = messages[-1] if messages else None
        # Reconnecting replaces the previous greeting instead of stacking "Welcome back" messages.
        replace = isinstance(last, AIMessage) and (last.additional_kwargs or {}).get("mode") == "greeting"
        message_id = str(last.id) if replace and last is not None else f"msg_{uuid.uuid4().hex[:12]}"
        part_id = f"txt_{uuid.uuid4().hex[:8]}"
        yield events.start(message_id, {"channel": "voice", "session_id": session_id, "greeting": True})
        yield events.text_start(part_id)
        for piece in chunked(text):
            yield events.text_delta(part_id, piece)
        yield events.text_end(part_id)
        if snapshot.values and not getattr(snapshot, "interrupts", ()):
            await self.graph.aupdate_state(config, {"messages": [AIMessage(
                content=text, id=message_id, additional_kwargs={"channel": "voice", "mode": "greeting"})]})
        yield events.finish({"channel": "voice", "greeting": True})

    async def remove_messages(self, session_id: str, message_ids: list[str]) -> None:
        """Drop voice turns cut short by barge-in: the caller's message and any reply nobody heard.

        The caller's words are carried into their next turn instead, so the thread reads as what was really said.
        """
        if not message_ids:
            return
        config = self.config(session_id)
        snapshot = await self.graph.aget_state(config)
        if getattr(snapshot, "interrupts", ()):  # never disturb a pending confirmation
            return
        doomed, dropping = [], False
        for message in (snapshot.values or {}).get("messages", []):
            if isinstance(message, HumanMessage):
                dropping = message.id in message_ids
            if dropping and message.id:
                doomed.append(RemoveMessage(id=message.id))
        if doomed:
            await self.graph.aupdate_state(config, {"messages": doomed})

    async def mark_interrupted(self, session_id: str, spoken_text: str, resume_from: str | None = None) -> bool:
        """Barge-in: keep the shared thread truthful by storing only what the caller heard.

        The rest is kept as ``unheard`` (from the sentence that was cut off), so a bare "ok" from the caller
        resumes it instead of dropping it.
        """
        config = self.config(session_id)
        snapshot = await self.graph.aget_state(config)
        if getattr(snapshot, "interrupts", ()):  # don't disturb a pending confirmation…
            self._talked_over.add(session_id)  # …but don't take an "ok" said over it as a yes
            return False
        last = next((m for m in reversed((snapshot.values or {}).get("messages", [])) if isinstance(m, AIMessage)),
                    None)
        if last is None or not spoken_text or len(spoken_text) >= len(str(last.content)):
            return False
        full = str(last.content)
        start = full.find(resume_from.strip()[:40]) if resume_from else -1
        unheard = full[start:] if start >= 0 else full[len(spoken_text):]
        await self.graph.aupdate_state(config, {"messages": [AIMessage(
            content=spoken_text, id=last.id,
            additional_kwargs={**(last.additional_kwargs or {}), "interrupted": True, "unheard": unheard.strip(),
                               "full_text_chars": len(full)})]})
        return True

    # ── session views ──────────────────────────────────────────────────────

    async def snapshot(self, session_id: str) -> dict[str, Any]:
        snapshot = await self.graph.aget_state(self.config(session_id))
        values = snapshot.values or {}
        verification = values.get("verification") or {}
        return {
            "session_id": session_id,
            "messages": history_for_ui(values.get("messages", [])),
            "customer": values.get("customer"),
            "verification": {"verified": bool(verification.get("verified")), "awaiting": verification.get("awaiting")},
            "pending_confirm": [{**i.value, "interrupt_id": i.id} for i in getattr(snapshot, "interrupts", ())],
            "chaos": (await load_flags(session_id)).to_dict(),
        }

    async def traces(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        pool = get_pool()
        if pool is None:
            return self._memory_traces[session_id][-limit:]
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT turn_id, channel, spans, totals, created_at FROM turn_traces WHERE session_id = %s "
                "ORDER BY created_at DESC LIMIT %s", (session_id, limit))
            rows = await cur.fetchall()
        return [dict(r) for r in reversed(rows)]

    async def _persist(self, trace: Trace, totals: dict[str, Any]) -> None:
        record = {"turn_id": trace.turn_id, "channel": trace.channel, "spans": trace.spans, "totals": totals}
        pool = get_pool()
        if pool is None:
            self._memory_traces[trace.session_id].append(record)
            return
        try:
            async with pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO turn_traces (turn_id, session_id, channel, spans, totals) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (turn_id) DO NOTHING",
                    (trace.turn_id, trace.session_id, trace.channel,
                     Jsonb(json.loads(json.dumps(trace.spans, default=str))), Jsonb(totals)))
        except Exception:
            log.exception("failed to persist trace %s", trace.turn_id)
