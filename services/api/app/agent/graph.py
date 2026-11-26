"""The support agent: a calibrated judge in front of a policy-constrained, LLM-assisted state machine.

    decide ─► (refuse | offtopic | smalltalk | ok/thanks/that's it | unclear) ──► respond
       ├────► escalate ─────────────────────────────────────────────────────► respond
       ├────► verify (fast path, no LLM) ─► plan | respond
       └────► plan (playbook or generative planner) ─► execute ─► assess ─► respond ─► confirm ─► respond
                                                                    └─► escalate ─► respond
Nodes read runtime dependencies from ``config["configurable"]["deps"]`` so tests can swap in stubs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel

from ..config import get_settings
from ..crm import CRM
from ..llm.decisions import (
    DECISION_TIMEOUT_S,
    VOICE_DECISION_TIMEOUT_S,
    Judgment,
    Support,
    check_support,
    is_acknowledgment,
    judge_turn,
)
from ..llm.models import AllModelsFailedError, stream_text, structured_call
from ..obs import events
from ..obs.tracer import current_trace
from ..otp import digits_in, extract_identifier, strip_credentials
from ..otp import extract_code_after_identifiers as extract_code
from ..policy_rules import evaluate
from ..rag.gate import retrieval_decision
from ..resilience import ChaosFlags, get_flags
from ..tools import ACCOUNT_TOOLS, ToolContext, run_tool
from . import templates
from .playbooks import PLAYBOOKS, choose_intent, playbook_for
from .prompts import ANSWER_SYSTEM, CHAT_STYLE, PLANNER_SYSTEM, TASKS, VOICE_STYLE
from .state import AgentState

log = logging.getLogger(__name__)
LOCKOUT_ATTEMPTS = 5
LOCKOUT_MINUTES = 30
HISTORY_MESSAGES = 8
LLM_MODES = {"answer", "propose", "propose_alternative", "ineligible", "action_done", "action_failed", "clarify"}
# A reply that offers a human in words ("Would you like me to connect you with…?"): a plain "yes" next accepts it.
_HANDOFF_OFFER_RE = re.compile(r"(would you like|do you want|shall i|should i|i can|want me to)[^.?!]{0,80}"
                               r"\b(human|agent|specialist|account manager|ticket|someone)\b", re.IGNORECASE)
# Severity for ticket priority: a service problem, or the caller asking for urgency.
_URGENT_RE = re.compile(r"\b(urgent(ly)?|immediately|asap|right away|as soon as possible|emergency|critical|"
                        r"high priority|priority (must|should|needs to) be high|outage|(is|are|went) down|"
                        r"not working|service (issue|problem)s?|can'?t (access|log ?in|sign ?in))\b", re.IGNORECASE)
BACKCHANNELS = frozenset({"ok", "okay", "mhm", "mm-hmm", "uh-huh", "right", "yeah", "i see", "got it", "alright"})


def words(text: str) -> list[str]:
    return re.findall(r"[\w'-]+", text.lower())


def is_backchannel(text: str) -> bool:
    """A bare "ok" / "mm-hmm": the caller is listening, not answering (over the agent's voice it means "go on")."""
    return " ".join(words(text)) in BACKCHANNELS


class NextStep(BaseModel):
    """Generative planner output (strict-mode safe: every field required, nullable where optional)."""

    decision: Literal["call_tools", "answer", "ask_user", "escalate"]
    tools: list[Literal["get_subscription", "get_contract_status", "get_incident_history", "search_policies"]]
    query: str | None
    reason: str


# ── dependencies (swappable in tests) ───────────────────────────────────────


async def _default_planner(messages: list[Any], flags: ChaosFlags) -> NextStep:
    step, _ = await structured_call(NextStep, messages, role="planner", flags=flags, temperature=0.1, max_tokens=300)
    return step


def _default_answer(messages: list[Any], flags: ChaosFlags, channel: str) -> AsyncIterator[str]:
    s = get_settings()
    voice = channel == "voice"
    return stream_text(messages, role="answer", flags=flags, max_tokens=350 if voice else 700,
                       first_token_timeout_s=s.first_token_timeout_voice_s if voice else s.first_token_timeout_chat_s)


@dataclass
class Deps:
    crm: CRM
    judge: Callable[..., Awaitable[Judgment]] = judge_turn
    support: Callable[..., Awaitable[Support]] = check_support
    planner: Callable[[list[Any], ChaosFlags], Awaitable[NextStep]] = _default_planner
    answer: Callable[[list[Any], ChaosFlags, str], AsyncIterator[str]] = _default_answer
    extra: dict[str, Any] = field(default_factory=dict)


def _deps(config: RunnableConfig) -> Deps:
    return config["configurable"]["deps"]


def _session(config: RunnableConfig) -> str:
    return config["configurable"]["thread_id"]


def _flags(config: RunnableConfig) -> ChaosFlags:
    return get_flags(_session(config))


def _write(part: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):  # outside a graph run there is no stream writer
        get_stream_writer()(part)


def _last_user_text(state: AgentState) -> str:
    for message in reversed(state.get("messages") or []):
        if isinstance(message, HumanMessage):
            return message.text if isinstance(message.text, str) else str(message.content)
    return ""


def _tool_ctx(state: AgentState, config: RunnableConfig) -> ToolContext:
    deps = _deps(config)
    customer = state.get("customer")
    return ToolContext(session_id=_session(config), crm=deps.crm,
                       customer=deps.crm.get(customer["id"]) if customer else None, flags=_flags(config))


def _recent(state: AgentState, current: str | None) -> list[str]:
    """The last few messages before the current one, labelled with who said them and on which channel.

    Chat and voice share one thread, so a spoken "did you get it?" can refer to something typed in chat.
    """
    messages = [m for m in (state.get("messages") or []) if isinstance(m, HumanMessage | AIMessage)]
    if current is not None and messages and isinstance(messages[-1], HumanMessage) and \
            str(messages[-1].content) == current:
        messages = messages[:-1]
    lines = []
    for m in messages[-4:]:
        who = "customer" if isinstance(m, HumanMessage) else "assistant"
        channel = (m.additional_kwargs or {}).get("channel")
        said = re.sub(r"(?<!\d)\d{6}(?!\d)", "••••••", " ".join(str(m.content).split()))  # codes aren't context
        lines.append(f"- {who}{f' ({channel})' if channel else ''}: {said[:220]}")
    return lines


def _context(state: AgentState, current: str | None = None) -> str:
    customer = state.get("customer")
    verification = state.get("verification") or {}
    lines = [f"Verified customer: {customer['name']} ({customer['tier']} plan)" if customer
             else "Verified customer: none"]
    awaiting = verification.get("awaiting")
    if awaiting == "code":
        lines.append("The assistant has just asked for the 6-digit verification code.")
    elif awaiting == "identifier":
        lines.append("The assistant has just asked for the account email or account number.")
    if pending := state.get("pending_action"):
        lines.append(f"The assistant proposed this action and is waiting for yes/no: {pending['summary']}")
    if intent := state.get("pending_intent"):
        lines.append(f"Request waiting on verification: {intent}")
    for done in state.get("completed_actions") or []:
        lines.append(f"Already completed this session: {done['summary']} (ref {done['reference_id']})")
    if recent := _recent(state, current):
        lines += ["Recent conversation, oldest first (chat and voice are one conversation):", *recent]
    return "\n".join(lines)


# ── nodes ──────────────────────────────────────────────────────────────────


def _decision_timeout(state: AgentState) -> float:
    """A voice caller is waiting in silence: give up on a slow Decision call sooner and use the fallback."""
    return VOICE_DECISION_TIMEOUT_S if state.get("channel") == "voice" else DECISION_TIMEOUT_S


def _previous_ai(state: AgentState) -> AIMessage | None:
    return next((m for m in reversed(state.get("messages") or []) if isinstance(m, AIMessage)), None)


def _conversational(j: Judgment, state: AgentState, text: str) -> tuple[str, str] | None:
    """Replies to the conversation rather than requests: thanks, ok, "no, that's it", yes or no to an offer.

    They need no tools (so no hold message) and never open a ticket by themselves. Probability mass is summed
    across related acts because short replies split it ("Yeah." → confirms 0.32, other 0.46).
    """
    if not words(text) or len(words(text)) > 8 or "?" in text:
        return None
    p = lambda act: j.p("user_act", act)  # noqa: E731
    # After "Would you like me to connect you with a human agent?", a "yes please" splits its probability
    # between confirming the offer and wanting a human (measured 0.49 / 0.50): both mean yes.
    if state.get("offer") == "handoff" and p("confirms") + p("acknowledges") + p("wants_human") >= 0.5:
        return "escalate", "accepted_offer"
    if p("done") + p("declines") >= 0.5:
        return "respond", "closing" if p("done") >= p("declines") else "declined_offer"
    if p("acknowledges") >= 0.5:
        previous = _previous_ai(state)
        if previous is not None and (previous.additional_kwargs or {}).get("unheard") and is_backchannel(text):
            return "respond", "resume"
        return "respond", "acknowledge"
    return None


def _unclear(j: Judgment, text: str) -> bool:
    """A stray word or garbled fragment ("WhatsApp"): ask again rather than search, plan or escalate on it."""
    support = max((v for k, v in j.intent_p.items() if k in PLAYBOOKS), default=0.0)
    return j.p("user_act", "unclear") >= 0.5 or (len(words(text)) <= 2 and support < 0.5)


def _route_from_judgment(j: Judgment, state: AgentState, text: str) -> tuple[str, str | None]:
    s = get_settings()
    strict = j.source != "decision-1"  # uncalibrated fallbacks need a higher bar
    margin = 0.15 if strict else 0.0
    if j.injection >= s.tau_injection + margin:
        return "respond", "refuse"
    if (j.user_act == "wants_human" and j.p("user_act", "wants_human") >= s.tau_human) or j.frustration >= 3:
        return "escalate", None
    awaiting = (state.get("verification") or {}).get("awaiting")
    if (j.user_act in ("gives_identifier", "gives_code") and (extract_code(text) or extract_identifier(text))) or \
       (awaiting == "code" and digits_in(text)) or (awaiting == "identifier" and extract_identifier(text)):
        return "verify", None  # partial digits too: callers say codes in chunks ("four two seven… one nine nine")
    if j.topic == "off_topic" and j.p("topic", "off_topic") >= s.tau_offtopic + margin:
        return "respond", "offtopic"
    if conversational := _conversational(j, state, text):
        return conversational
    if j.topic == "smalltalk" and j.intent == "other":
        return "respond", "smalltalk"
    if _unclear(j, text):
        return "respond", "unclear"
    return "plan", None


def _low_information(state: AgentState) -> bool:
    """Too brief or unclear to justify a ticket: ask a clarifying question instead of escalating."""
    j = state.get("judgment") or {}
    return len(words(_last_user_text(state))) <= 4 or (j.get("user_act_p") or {}).get("question", 0.0) < 0.5


def _with_context(question: str, context: str) -> str:
    """The question Decision 1 checks answers against: the new one, read in light of the earlier one."""
    return f"{question}\n(A follow-up to the customer's earlier question: \"{context}\")" if context else question


def _followup_context(state: AgentState, text: str) -> str:
    """A short follow-up ("the forty-nine dollar one") means something only next to the caller's previous question."""
    if len(words(text)) > 8:
        return ""
    earlier = [m for m in (state.get("messages") or []) if isinstance(m, HumanMessage)][:-1]
    for message in reversed(earlier[-3:]):
        said = strip_credentials(message.text if isinstance(message.text, str) else str(message.content))
        if extract_identifier(said) or extract_code(said) or is_acknowledgment(said) or len(words(said)) < 3:
            continue  # credentials or a bare "ok" carry no topic
        return said
    return ""


async def decide(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps, flags = _deps(config), _flags(config)
    text = _last_user_text(state)
    j = await deps.judge(text, _context(state, current=text), pending_action=bool(state.get("pending_action")),
                         force_fallback=flags.decision_down, timeout_s=_decision_timeout(state))
    route, mode = _route_from_judgment(j, state, text)
    s = get_settings()
    _write(events.data("judgment", {
        "source": j.source, "latency_ms": j.latency_ms, "injection": round(j.injection, 4),
        "topic": j.topic, "topic_p": j.topic_p, "user_act": j.user_act, "user_act_p": j.user_act_p,
        "intent": j.intent, "intent_p": j.intent_p, "frustration": round(j.frustration, 2), "approves": j.approves,
        "route": mode or route,
        "thresholds": {"injection": s.tau_injection, "off_topic": s.tau_offtopic, "human": s.tau_human,
                       "intent": s.tau_intent},
    }, transient=True))
    if mode == "refuse":
        _write(events.data("guardrail", {"kind": "injection", "verdict": "blocked", "score": round(j.injection, 3)}))
    elif mode == "offtopic":
        _write(events.data("guardrail", {"kind": "scope", "verdict": "off_topic",
                                         "score": round(j.p("topic", "off_topic"), 3)}))
    update: dict[str, Any] = {"judgment": j.to_dict(), "route": route, "response_mode": mode}
    if mode == "accepted_offer":  # "yes" to "Would you like me to connect you with a human agent?"
        update.update(response_mode=None, escalation_reason="customer_requested_human")
    if route == "verify" and not state.get("pending_intent") and j.intent in PLAYBOOKS:
        remainder = strip_credentials(text)
        is_question = not (extract_identifier(remainder) or extract_code(remainder)) and len(remainder.split()) >= 3
        if is_question:  # "Refund me? Account AC-2088, code 615032": verify, then carry on with the request
            update.update(pending_intent=j.intent, pending_query=remainder)
    return update


async def verify(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Identity fast path: code extraction + constant-time compare in code. No LLM decides validity."""
    deps = _deps(config)
    text = _last_user_text(state)
    v: dict[str, Any] = dict(state.get("verification") or {"attempts": 0})
    locked_until = v.get("locked_until")
    if locked_until and datetime.fromisoformat(locked_until) > datetime.now(UTC):
        return {"verification": v, "response_mode": "locked", "route": "respond"}
    ctx = _tool_ctx(state, config)
    identifier, code = extract_identifier(text), extract_code(text)
    if v.get("awaiting") == "code" and not code and not identifier:
        # A code spoken in chunks: keep the digits until there are six.
        partial = (v.get("partial_code") or "") + digits_in(text)
        if len(partial) < 6:
            v["partial_code"] = partial
            return {"verification": v, "response_mode": "partial_code", "route": "respond"}
        code, v["partial_code"] = partial[:6], None

    if identifier and (identifier != v.get("identifier") or not v.get("customer_id")):
        res = await run_tool("verify_identity", {"identifier": identifier}, ctx)
        if not res.ok:
            return {"verification": v, "response_mode": "tool_failure", "route": "respond",
                    "tool_errors": [{"tool": "verify_identity", "error": res.error}]}
        if res.output["status"] == "not_found":
            v.update(identifier=None, customer_id=None, awaiting="identifier")
            return {"verification": v, "response_mode": "identifier_not_found", "route": "respond"}
        v.update(identifier=identifier, customer_id=res.output["customer_id"], awaiting="code",
                 sent_to=res.output["sent_to"], partial_code=None)
        if not code:
            return {"verification": v, "response_mode": "ask_code", "route": "respond"}

    if code:
        if not v.get("customer_id"):
            v["awaiting"] = "identifier"
            return {"verification": v, "response_mode": "ask_identifier", "route": "respond"}
        res = await run_tool("verify_identity", {"identifier": v["identifier"], "code": code,
                                                 "expected_customer_id": v["customer_id"]}, ctx)
        if res.ok and res.output["status"] == "verified":
            customer = deps.crm.get(v["customer_id"])
            v.update(verified=True, awaiting=None, attempts=0, locked_until=None)
            update: dict[str, Any] = {
                "verification": v, "facts": {},
                "customer": {"id": customer.id, "name": customer.name, "tier": customer.subscription.tier,
                             "company": customer.company},
            }
            if state.get("pending_intent"):
                return {**update, "route": "plan", "resumed_intent": True}
            return {**update, "response_mode": "verified", "route": "respond"}
        v["attempts"] = int(v.get("attempts") or 0) + 1
        if v["attempts"] >= LOCKOUT_ATTEMPTS:
            v["locked_until"] = (datetime.now(UTC) + timedelta(minutes=LOCKOUT_MINUTES)).isoformat()
            return {"verification": v, "response_mode": "locked", "route": "respond"}
        return {"verification": v, "response_mode": "invalid_code", "route": "respond"}

    v["awaiting"] = "identifier"
    return {"verification": v, "response_mode": "ask_identifier", "route": "respond"}


def _planner_messages(state: AgentState) -> list[Any]:
    customer = state.get("customer")
    facts = {"verified": bool(customer), "tier": customer["tier"] if customer else None}
    history = [m for m in (state.get("messages") or []) if isinstance(m, HumanMessage | AIMessage)][-6:]
    return [SystemMessage(PLANNER_SYSTEM), SystemMessage(f"STATE: {json.dumps(facts)}"), *history]


async def plan(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps, s = _deps(config), get_settings()
    j = state.get("judgment") or {}
    verified = bool(state.get("customer"))
    text = _last_user_text(state)
    intent: str | None = None
    question = text
    if state.get("resumed_intent") and state.get("pending_intent"):
        intent, question = state["pending_intent"], state.get("pending_query") or text
    else:
        intent = choose_intent(j.get("intent_p") or {}, s.tau_intent)

    if not verified and extract_identifier(text) and not state.get("resumed_intent"):
        # Credentials in the message: verify first, then resume the (possibly ambiguous) request.
        ranked = sorted((j.get("intent_p") or {}).items(), key=lambda kv: kv[1], reverse=True)
        parked = intent or next((k for k, _ in ranked if k in PLAYBOOKS), "account_status")
        return {"pending_intent": parked, "pending_query": strip_credentials(text), "route": "verify"}

    pb = playbook_for(intent)
    if pb is not None:
        if pb.needs_account and not verified:
            parked = {"pending_intent": intent, "pending_query": strip_credentials(text)}
            if extract_identifier(text):  # question + credentials in one message: verify, then carry on
                return {**parked, "route": "verify"}
            v = dict(state.get("verification") or {"attempts": 0})
            v["awaiting"] = "identifier"
            return {**parked, "verification": v, "response_mode": "ask_identifier", "route": "respond"}
        tools = [t for t in pb.tools if verified or t not in ACCOUNT_TOOLS]
        context = _followup_context(state, question)
        probs = j.get("intent_p") or {}
        p_label = "+".join(f"{n}={probs.get(n, 0):.2f}" for n in (intent or "").split("+"))
        p = {"source": "playbook", "intent": intent, "tools": tools, "query": question, "context": context,
             "focus": pb.focus, "action": pb.action, "action_mode": pb.action_mode,
             "question": _with_context(question, context),
             "reason": f"Decision 1 intent {p_label}" + (" (ambiguous: merged, no action)" if "+" in (intent or "")
                                                          else "")}
        _write(events.data("plan", p, transient=True))
        return {"plan": p, "pending_intent": None, "pending_query": None, "route": "execute"}

    try:  # low-confidence / long-tail request: generative planner
        step = await deps.planner(_planner_messages(state), _flags(config))
    except AllModelsFailedError:
        step = NextStep(decision="call_tools", tools=["search_policies"], query=text, reason="planner unavailable")
    tools = list(dict.fromkeys(step.tools))
    if step.decision == "escalate":
        if _low_information(state):  # a stray word is not a reason to open a ticket
            return {"response_mode": "clarify", "route": "respond"}
        return {"route": "escalate"}
    if step.decision == "ask_user":
        return {"response_mode": "clarify", "route": "respond"}
    if any(t in ACCOUNT_TOOLS for t in tools) and not verified:
        v = dict(state.get("verification") or {"attempts": 0})
        v["awaiting"] = "identifier"
        return {"pending_intent": "account_status", "pending_query": text, "verification": v,
                "response_mode": "ask_identifier", "route": "respond"}
    if "search_policies" not in tools:
        tools.append("search_policies")  # never answer policy questions without sources
    context = _followup_context(state, text)
    p = {"source": "planner", "intent": j.get("intent"), "tools": tools, "query": step.query or text,
         "context": context, "action": None, "action_mode": "offer",
         "question": _with_context(text, context), "reason": step.reason}
    _write(events.data("plan", p, transient=True))
    return {"plan": p, "route": "execute"}


def _hit_dicts(retrieval: Any) -> dict[str, Any]:
    return {
        "query": retrieval.query, "tiers": retrieval.tiers, "mode": retrieval.mode,
        "top_score": retrieval.top_score,
        "hits": [{"doc_id": h.doc_id, "doc_title": h.doc_title, "section": h.section_path, "content": h.content,
                  "rerank": round(h.rerank, 4)} for h in retrieval.hits],
    }


async def execute(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    p = state["plan"] or {}
    ctx = _tool_ctx(state, config)
    def args(name: str) -> dict[str, Any]:
        if name != "search_policies":
            return {}
        return {"query": p["query"], "focus": p.get("focus") or "", "context": p.get("context") or ""}

    calls = [run_tool(name, args(name), ctx) for name in p["tools"]]
    results = await asyncio.gather(*calls)
    facts = dict(state.get("facts") or {})
    errors: list[dict[str, Any]] = []
    retrieval = None
    for r in results:
        if not r.ok:
            errors.append({"tool": r.name, "error": r.error})
        elif r.name == "get_subscription":
            facts["subscription"] = r.output
        elif r.name == "get_contract_status":
            facts["contract"] = r.output
        elif r.name == "get_incident_history":
            facts["incidents"] = r.output
        elif r.name == "search_policies":
            retrieval = _hit_dicts(r.data)
    return {"facts": facts, "retrieval": retrieval, "tool_errors": errors}


def _facts_text(state: AgentState) -> str:
    """Everything deterministic the answer may state: CRM facts + policy-as-code results."""
    return json.dumps({"customer": state.get("customer"), **(state.get("facts") or {}),
                       "eligibility": state.get("eligibility"), "proposed_action": state.get("pending_action"),
                       "action_result": state.get("action_result"),
                       "completed_actions": state.get("completed_actions") or []}, default=str)


def _already_done(state: AgentState, action: str, params: dict[str, Any]) -> dict[str, Any] | None:
    for done in state.get("completed_actions") or []:
        if done["action"] == action and done["params"] == params:
            return done
    return None


async def assess(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    """Policy gate after tools: retrieval confidence, tool failures, and action eligibility (policy-as-code)."""
    deps, s, flags = _deps(config), get_settings(), _flags(config)
    p = state.get("plan") or {}
    retrieval = state.get("retrieval")
    errors = state.get("tool_errors") or []
    update: dict[str, Any] = {"response_mode": "answer", "route": "respond"}

    if retrieval is not None:
        sources = [h["content"] for h in retrieval["hits"]]
        support = await deps.support(p.get("question") or "", sources, facts=_facts_text(state),
                                     force_fallback=flags.decision_down, timeout_s=_decision_timeout(state))
        decision = retrieval_decision(retrieval["top_score"], support.answerable, s, followup=bool(p.get("context")))
        gate = {"decision": decision, "top_score": round(retrieval["top_score"], 4),
                "answerable": support.answerable, "source": support.source,
                "thresholds": {"rerank_low": s.tau_rerank_low, "rerank_high": s.tau_rerank_high,
                               "answerable": s.tau_answerable}}
        update["retrieval_gate"] = gate
        _write(events.data("guardrail", {"kind": "retrieval", "verdict": decision, **gate}))
        if decision == "escalate" and not p.get("action"):
            if _low_information(state):  # "the forty-nine dollar one": ask what they mean, don't open a ticket
                return {**update, "response_mode": "clarify"}
            return {**update, "route": "escalate"}

    failed_account = [e for e in errors if e["tool"] in ACCOUNT_TOOLS]
    if failed_account:
        return {**update, "response_mode": "tool_failure"}

    action, customer_ref = p.get("action"), state.get("customer")
    if action and customer_ref:
        customer = deps.crm.get(customer_ref["id"])
        e = evaluate(action, customer)
        update["eligibility"] = e.__dict__
        _write(events.data("eligibility", e.__dict__))
        if e.eligible and (done := _already_done(state, e.action, e.params)):
            _write(events.data("eligibility", {**e.__dict__, "already_completed": done["reference_id"]}))
            return update  # answer from completed_actions instead of proposing it twice
        if e.eligible:
            return {**update, "response_mode": "propose", "pending_action": _pending(e)}
        if e.alternative:
            alt = evaluate(e.alternative, customer)
            if alt.eligible:
                return {**update, "response_mode": "propose_alternative", "pending_action": _pending(alt),
                        "eligibility": {**e.__dict__, "alternative_summary": alt.summary}}
        if p.get("action_mode") == "offer":
            return {**update, "response_mode": "ineligible"}
    return update


def _pending(e: Any) -> dict[str, Any]:
    return {"id": f"act_{uuid.uuid4().hex[:10]}", "action": e.action, "params": e.params, "summary": e.summary,
            "reason": e.reason}


async def confirm(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    pending = state.get("pending_action")
    if not pending:
        return {"route": "end"}
    decision = interrupt({"interrupt_id": pending["id"], "action": pending["action"], "params": pending["params"],
                          "summary": pending["summary"]})
    update: dict[str, Any] = {"pending_action": None, **{k: v for k, v in _turn_reset().items()}}
    if text := decision.get("text"):
        message_id = decision.get("message_id") or f"msg_{uuid.uuid4().hex[:10]}"
        update["messages"] = [HumanMessage(content=text, id=message_id,
                                           additional_kwargs={"channel": state.get("channel")})]
    if decision.get("superseded"):
        return {**update, "route": "end"}
    if not decision.get("approved"):
        return {**update, "response_mode": "action_declined", "route": "respond"}
    res = await run_tool("execute_action", {"action": pending["action"], "params": pending["params"]},
                         _tool_ctx(state, config))
    if res.ok:
        completed = [*(state.get("completed_actions") or []),
                     {"action": pending["action"], "params": pending["params"],
                      "reference_id": res.output["reference_id"], "summary": pending["summary"]}]
        return {**update, "action_result": res.output, "completed_actions": completed, "response_mode": "action_done",
                "route": "respond"}
    return {**update, "response_mode": "action_failed", "route": "escalate",
            "tool_errors": [{"tool": "execute_action", "error": res.error}]}


def _turn_reset() -> dict[str, Any]:
    return {"retrieval": None, "retrieval_gate": None, "eligibility": None}


def _urgent(state: AgentState) -> bool:
    """Any message so far reports a service problem or asks for urgency, or the caller is getting frustrated."""
    said = " ".join(str(m.content) for m in state.get("messages") or [] if isinstance(m, HumanMessage))
    return bool(_URGENT_RE.search(said)) or float((state.get("judgment") or {}).get("frustration") or 0) >= 2


async def escalate(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    j = state.get("judgment") or {}
    customer = state.get("customer")
    text = _last_user_text(state)
    ctx = _tool_ctx(state, config)
    if ticket := state.get("ticket"):  # one ticket per conversation: add to it instead of opening another
        res = await run_tool("update_handoff_ticket", {"ticket_id": ticket["ticket_id"], "urgent": _urgent(state),
                                                       "note": f'Customer added: "{text[:300]}"'}, ctx)
        if res.ok:
            escalation = {**ticket, **res.output}
            _write(events.data("escalation", escalation))
            return {"escalation": escalation, "ticket": escalation, "response_mode": "ticket_updated",
                    "route": "respond"}
    if state.get("response_mode") == "action_failed":
        reason = "action_failed"
    elif state.get("escalation_reason"):
        reason = state["escalation_reason"]
    elif j.get("user_act") == "wants_human":
        reason = "customer_requested_human"
    elif (j.get("frustration") or 0) >= 3:
        reason = "customer_frustrated"
    elif (state.get("retrieval_gate") or {}).get("decision") == "escalate":
        reason = "low_confidence_answer"
    else:
        reason = "needs_specialist"
    summary = (f"{customer['name']} ({customer['tier']}) " if customer else "Unverified customer ") + \
        f"asked: \"{text[:300]}\". Intent: {j.get('intent')}. Reason: {reason}."
    res = await run_tool("create_handoff_ticket", {"reason": reason, "summary": summary, "urgent": _urgent(state)},
                         ctx)
    escalation = {**res.output, "reason": reason} if res.ok else {"error": res.error, "reason": reason}
    _write(events.data("escalation", escalation))
    return {"escalation": escalation, "ticket": escalation if res.ok else ticket,
            "response_mode": "escalated" if res.ok else "degraded", "route": "respond"}


def _answer_messages(state: AgentState, mode: str, channel: str) -> list[Any]:
    retrieval = state.get("retrieval") or {}
    sources = "\n\n".join(f"[{i + 1}] {h['doc_title']} › {h['section'].split(' › ')[-1]}\n{h['content']}"
                          for i, h in enumerate(retrieval.get("hits") or []))
    pending = state.get("pending_action") or {}
    eligibility = state.get("eligibility") or {}
    task = TASKS[mode].format(summary=pending.get("summary", ""), reason=eligibility.get("reason", ""))
    gate = (state.get("retrieval_gate") or {}).get("decision")
    if gate == "caveat":
        task += " The sources only partly cover this: say what they do cover and offer a human agent for the rest."
    blocks = [
        f"ACCOUNT FACTS:\n{_facts_text(state)}",
        f"SOURCES:\n{sources or '(none)'}",
        f"ACTION RESULT:\n{json.dumps(state.get('action_result')) if state.get('action_result') else '(none)'}",
        f"ELIGIBILITY:\n{json.dumps(eligibility, default=str) if eligibility else '(none)'}",
        f"TASK: {task}",
    ]
    history = [m for m in (state.get("messages") or []) if isinstance(m, HumanMessage | AIMessage)]
    history = history[-HISTORY_MESSAGES:]
    if history and isinstance(history[-1], AIMessage):  # providers reject a trailing assistant turn ("prefill")
        history.append(HumanMessage(content="Please continue."))
    return [SystemMessage(ANSWER_SYSTEM + "\n\n" + (VOICE_STYLE if channel == "voice" else CHAT_STYLE)),
            *history, SystemMessage("\n\n".join(blocks))]


async def _generate(deps: Deps, messages: list[Any], flags: ChaosFlags, channel: str,
                    on_text: Callable[[str], None] | None) -> str:
    chunks: list[str] = []
    async for piece in deps.answer(messages, flags, channel):
        chunks.append(piece)
        if on_text is not None:
            on_text(piece)
    return "".join(chunks).strip()


async def respond(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
    deps, flags = _deps(config), _flags(config)
    channel = state.get("channel") or "chat"
    mode = state.get("response_mode") or "answer"
    message_id = f"{config['configurable'].get('message_id') or 'msg'}-{uuid.uuid4().hex[:6]}"
    part_id = f"txt_{uuid.uuid4().hex[:8]}"
    trace = current_trace.get()
    opened = False

    def emit(piece: str) -> None:
        nonlocal opened
        if not opened:
            _write(events.text_start(part_id))
            opened = True
        if trace is not None:
            trace.mark_first_text()
        _write(events.text_delta(part_id, piece))

    if mode not in LLM_MODES:
        text = templates.render(mode, state, channel)
        for piece in templates.chunked(text):
            emit(piece)
    else:
        messages = _answer_messages(state, mode, channel)
        gate = (state.get("retrieval_gate") or {}).get("decision")
        buffered = gate == "caveat" or (channel == "voice" and gate is not None and gate != "answer")
        try:
            text = await _generate(deps, messages, flags, channel, None if buffered else emit)
            if state.get("retrieval") and mode in ("answer", "ineligible", "propose"):
                text = await _grounding_check(state, deps, flags, channel, messages, text, buffered, emit)
            elif buffered:
                for piece in templates.chunked(text):
                    emit(piece)
        except AllModelsFailedError:
            text = ""
        if not text:
            text = templates.render("degraded", state, channel)
            _write(events.data("fallback", {"role": "answer", "from": "all models", "to": "template",
                                            "reason": "every generative model failed"}, transient=True))
            for piece in templates.chunked(text):
                emit(piece)
    if opened:
        _write(events.text_end(part_id))
    ai = AIMessage(content=text, id=message_id,
                   additional_kwargs={"channel": channel, "mode": mode, "turn_id": state.get("turn_id")})
    offered = mode not in ("escalated", "ticket_updated", "action_done", "action_declined") and \
        _HANDOFF_OFFER_RE.search(text)
    return {"messages": [ai], "response_mode": mode, "offer": "handoff" if offered else None,
            "route": "confirm" if mode in ("propose", "propose_alternative") else "end"}


async def _grounding_check(state: AgentState, deps: Deps, flags: ChaosFlags, channel: str, messages: list[Any],
                           text: str, buffered: bool, emit: Callable[[str], None]) -> str:
    """Secondary verification with Decision 1. Buffered answers are verified before anyone sees them."""
    s = get_settings()
    retrieval = state.get("retrieval") or {}
    sources = [h["content"] for h in retrieval.get("hits") or []]
    question = (state.get("plan") or {}).get("question") or _last_user_text(state)
    support = await deps.support(question, sources, facts=_facts_text(state), answer=text,
                                 force_fallback=flags.decision_down, timeout_s=_decision_timeout(state))
    grounded = support.supported is None or (support.supported >= s.tau_grounded and (support.contradicts or 0) < 0.5)
    label = "unverified" if support.supported is None else "supported" if grounded else "unsupported"
    verdict = {"kind": "grounding", "verdict": label,
               "supported": support.supported, "contradicts": support.contradicts, "buffered": buffered,
               "threshold": s.tau_grounded}
    if not grounded and buffered:  # one stricter regeneration, then a safe answer
        stricter = [*messages, SystemMessage("Your previous draft included claims not found in SOURCES. Rewrite "
                                             "using only facts explicitly stated in SOURCES or ACCOUNT FACTS.")]
        text = await _generate(deps, stricter, flags, channel, None)
        retry = await deps.support(question, sources, facts=_facts_text(state), answer=text,
                                   force_fallback=flags.decision_down, timeout_s=_decision_timeout(state))
        grounded = retry.supported is None or retry.supported >= s.tau_grounded
        verdict.update({"regenerated": True, "supported_after_retry": retry.supported})
        if not grounded:
            text = templates.render("unverified", state, channel)
            verdict["verdict"] = "replaced_with_safe_reply"
    _write(events.data("guardrail", verdict))
    if buffered:
        for piece in templates.chunked(text):
            emit(piece)
    elif not grounded:
        tail = templates.render("unverified_tail", state, channel)
        emit(tail)
        text += tail
    return text


# ── graph wiring ───────────────────────────────────────────────────────────


def _next(state: AgentState) -> str:
    return state.get("route") or "respond"


def build_graph(checkpointer: Any) -> Any:
    g = StateGraph(AgentState)  # pyrefly: ignore[bad-specialization]  # checker limitation with total=False TypedDicts
    for name, fn in [("decide", decide), ("verify", verify), ("plan", plan), ("execute", execute),
                     ("assess", assess), ("confirm", confirm), ("escalate", escalate), ("respond", respond)]:
        g.add_node(name, fn)
    g.add_edge(START, "decide")
    g.add_conditional_edges("decide", _next, {"respond": "respond", "escalate": "escalate", "verify": "verify",
                                              "plan": "plan"})
    g.add_conditional_edges("verify", _next, {"plan": "plan", "respond": "respond"})
    g.add_conditional_edges("plan", _next, {"execute": "execute", "respond": "respond", "escalate": "escalate",
                                            "verify": "verify"})
    g.add_edge("execute", "assess")
    g.add_conditional_edges("assess", _next, {"respond": "respond", "escalate": "escalate"})
    g.add_edge("escalate", "respond")
    g.add_conditional_edges("respond", _next, {"confirm": "confirm", "end": END})
    g.add_conditional_edges("confirm", _next, {"respond": "respond", "escalate": "escalate", "end": END})
    return g.compile(checkpointer=checkpointer)


def history_for_ui(messages: list[AnyMessage]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        if isinstance(m, HumanMessage | AIMessage):
            extra = m.additional_kwargs or {}
            out.append({"id": m.id, "role": "user" if isinstance(m, HumanMessage) else "assistant",
                        "text": m.text if isinstance(m.text, str) else str(m.content),
                        "channel": extra.get("channel"), "interrupted": bool(extra.get("interrupted"))})
    return out
