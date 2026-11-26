"""LangGraph state. Per-turn fields are reset by the turn runner; identity/facts persist on the thread."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    channel: str  # "chat" | "voice"
    turn_id: str

    # persists across turns (and across chat ↔ voice)
    verification: dict[str, Any]       # identifier, customer_id, awaiting, attempts, locked_until, verified
    customer: dict[str, Any] | None    # compact profile once verified
    facts: dict[str, Any]              # subscription / contract / incidents from tools
    pending_intent: str | None         # request parked while identity is verified
    pending_query: str | None
    pending_action: dict[str, Any] | None
    completed_actions: list[dict[str, Any]]  # never propose the same action twice
    offer: str | None                  # what the last reply offered in words ("handoff"); lives one turn
    ticket: dict[str, Any] | None      # the conversation's handoff ticket: later requests update it

    # per turn
    judgment: dict[str, Any] | None
    route: str | None
    plan: dict[str, Any] | None
    retrieval: dict[str, Any] | None
    retrieval_gate: dict[str, Any] | None
    tool_errors: list[dict[str, Any]]
    eligibility: dict[str, Any] | None
    action_result: dict[str, Any] | None
    escalation: dict[str, Any] | None
    response_mode: str | None
    resumed_intent: bool
    escalation_reason: str | None


PER_TURN_RESET: dict[str, Any] = {
    "judgment": None, "route": None, "plan": None, "retrieval": None, "retrieval_gate": None, "tool_errors": [],
    "eligibility": None, "action_result": None, "escalation": None, "response_mode": None, "resumed_intent": False,
    "escalation_reason": None,
}
