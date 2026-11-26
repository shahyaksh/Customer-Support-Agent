"""Deterministic replies (no LLM): guardrails, verification steps, escalations and degraded mode.

Instant, free, and they keep working when every model is down. Each has a chat and a voice variant.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from .state import AgentState

INTENT_PHRASES = {
    "sla_credit": "check your service credits", "refund": "look into a refund", "renewal": "help with your contract",
    "billing": "help with your billing", "security": "help with your account security",
    "account_status": "look up your account",
}


def _first_name(state: AgentState) -> str:
    customer = state.get("customer") or {}
    return str(customer.get("name", "")).split(" ")[0]


def _last(state: AgentState, kind: str) -> Any:
    """The latest message of a type ("human" or "ai") in the thread."""
    return next((m for m in reversed(state.get("messages") or []) if getattr(m, "type", None) == kind), None)


def _replied_before(state: AgentState) -> bool:
    """Has the assistant said anything besides a greeting?"""
    return any(getattr(m, "type", None) == "ai" and (m.additional_kwargs or {}).get("mode") != "greeting"
               for m in state.get("messages") or [])


def render(mode: str, state: AgentState, channel: str) -> str:
    voice = channel == "voice"
    v = state.get("verification") or {}
    name = _first_name(state)
    if mode == "refuse":
        return ("I can't help with that request. I can help with your Acme Cloud account, billing, service credits, "
                "security and policies. What do you need?")
    if mode == "offtopic":
        return ("I'm Acme Cloud's support assistant, so I can only help with Acme Cloud accounts, billing, plans and "
                "policies. Is there something about your account I can help with?")
    if mode == "smalltalk":
        hello = f"Hi {name}!" if name else "Hi!"
        if _replied_before(state):
            return f"{hello} What else can I help with?"
        return (f"{hello} I'm Acme Cloud's support assistant. I can help with billing, refunds, service credits, "
                "contracts and account security. What can I do for you?")
    if mode == "acknowledge":
        said = str(getattr(_last(state, "human"), "content", "")).lower()
        if "thank" in said:
            return f"You're welcome{', ' + name if name else ''}! Is there anything else I can help with?"
        previous = (getattr(_last(state, "ai"), "additional_kwargs", None) or {}).get("mode")
        if previous in ("acknowledge", "declined_offer"):
            return "I'm here whenever you need me."  # don't ask "anything else?" twice in a row
        return "Okay. Is there anything else I can help with?"
    if mode == "closing":
        return (f"You're welcome{', ' + name if name else ''}. Thanks for contacting Acme Cloud, and have a great "
                "day!")
    if mode == "declined_offer":
        return "No problem. Is there anything else I can help with?"
    if mode == "unclear":
        return ("Sorry, I didn't catch that. Could you say it again?" if voice else
                "Sorry, I didn't quite get that. Could you tell me a bit more about what you need?")
    if mode == "resume":  # the caller said "ok" over the agent: carry on from the sentence they talked over
        previous = getattr(_last(state, "ai"), "additional_kwargs", None) or {}
        return str(previous.get("unheard") or "") or "Is there anything else I can help with?"
    if mode == "reask":
        pending = state.get("pending_action") or {}
        summary = pending.get("summary", "the change I proposed.")
        return f"Just to confirm: {summary} Shall I go ahead? Please say yes or no."
    if mode == "ask_identifier":
        purpose = INTENT_PHRASES.get(state.get("pending_intent") or "", "help with that")
        ask = ("what's your account number? It starts with A C." if voice else
               "what's the email address or account number (it looks like AC-1234) on your Acme Cloud account?")
        return f"I can {purpose}. First I need to verify your identity: {ask}"
    if mode == "ask_code":
        return (f"Thanks. I've sent a 6-digit verification code to {v.get('sent_to', 'the email on file')}. "
                "Please tell me the code.")
    if mode == "partial_code":
        return "Got it. Go on." if voice else "Thanks. Please send the remaining digits of the code."
    if mode == "identifier_not_found":
        return ("I couldn't find an account with that email or account number. Could you double-check it?")
    if mode == "invalid_code":
        remaining = max(0, 5 - int(v.get("attempts") or 0))
        return f"That code didn't match. Please try again; you have {remaining} attempts left."
    if mode == "locked":
        return ("For security, verification is locked for 30 minutes after too many attempts. I can open a ticket for "
                "a human agent if you need help sooner.")
    if mode == "verified":
        return f"Thanks, {name}, you're verified. How can I help today?"
    if mode == "action_declined":
        return "No problem, I haven't made any changes. Is there anything else I can help with?"
    if mode == "escalated":
        e = state.get("escalation") or {}
        lead = {
            "customer_requested_human": "Of course.",
            "customer_frustrated": "I'm sorry about the trouble.",
            "low_confidence_answer": "I want to make sure you get an accurate answer.",
            "action_failed": "I'm sorry, I couldn't complete that action.",
        }.get(e.get("reason", ""), "This needs a specialist.")
        ticket = f"ticket {e.get('ticket_id')}" if not voice else "a ticket"
        return (f"{lead} I've passed this to a human agent with a summary of our conversation ({ticket}, "
                f"{e.get('priority', 'normal')} priority). They'll get back to you {e.get('eta', 'soon')}.")
    if mode == "ticket_updated":
        e = state.get("escalation") or {}
        ref = f"ticket {e.get('ticket_id')}" if not voice else "your ticket"
        if e.get("raised"):
            lead = f"I've raised {ref} to high priority and added your message to it."
        else:
            lead = (f"Your request is already with our team ({ref}, {e.get('priority', 'normal')} priority), and "
                    "I've added your message so they see it.")
        return f"{lead} They'll get back to you {e.get('eta', 'soon')}."
    if mode == "tool_failure":
        return ("I'm having trouble reaching our account systems right now, so I can't look that up. "
                "Please try again in a minute, or I can open a ticket so a human agent follows up.")
    if mode == "unverified":
        return ("I want to be careful here: I couldn't confirm that answer against our policies, so I'd rather not "
                "guess. I can connect you with a human agent to confirm.")
    if mode == "unverified_tail":
        return (" I couldn't fully verify part of this against our policies, so a human agent can confirm it."
                if voice else "\n\n_I couldn't fully verify part of this against our policies; a human agent can "
                              "confirm it._")
    if mode == "degraded":
        pending = state.get("pending_action")
        if pending:
            return f"{pending['summary']} Shall I go ahead?"
        return ("I'm having trouble reaching my language service right now. Please try again in a moment, or I can "
                "open a ticket for a human agent.")
    return "How can I help with your Acme Cloud account?"


def greeting(state: dict[str, Any]) -> str:
    customer = state.get("customer") or {}
    first = str(customer.get("name", "")).split(" ")[0]
    if not first:
        return "Hi, this is Acme Cloud support. How can I help you today?"
    pending = state.get("pending_action")
    if pending:
        action = pending["summary"][0].lower() + pending["summary"][1:]
        return f"Welcome back, {first}. We were about to {action} Should I go ahead?"
    return f"Welcome back, {first}. We can carry on where we left off. What can I help with?"


def chunked(text: str, words: int = 3) -> Iterator[str]:
    """Re-chunk fixed text into small deltas so it streams like model output."""
    tokens = re.findall(r"\S+\s*", text)
    for i in range(0, len(tokens), words):
        yield "".join(tokens[i:i + words])
