"""Mock support tools + the executor that runs them.

The executor owns everything the brief cares about for tool use: live progress parts for the UI,
per-tool timeouts, jittered retries for idempotent reads, a circuit breaker, chaos injection, spans,
and idempotent side effects (a retried `execute_action` can never double-issue a credit).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from psycopg.types.json import Jsonb

from .crm import CRM, Customer
from .db import get_pool
from .obs import events
from .obs.tracer import span
from .otp import codes_match
from .policy_rules import ticket_priority
from .rag.retrieve import retrieve
from .resilience import ChaosFlags, CircuitOpenError, ToolError, breaker, retry_async

log = logging.getLogger(__name__)

TITLES = {
    "verify_identity": "Verify identity",
    "get_subscription": "Look up subscription",
    "get_contract_status": "Check contract status",
    "get_incident_history": "Check incident history",
    "search_policies": "Search support policies",
    "create_handoff_ticket": "Hand off to a human agent",
    "update_handoff_ticket": "Update the handoff ticket",
    "execute_action": "Execute action",
}
ACCOUNT_TOOLS = ("get_subscription", "get_contract_status", "get_incident_history")
READ_ONLY = {*ACCOUNT_TOOLS, "search_policies"}
TIMEOUT_S = {"search_policies": 12.0, "execute_action": 5.0, "create_handoff_ticket": 5.0,
             "update_handoff_ticket": 5.0}
DEFAULT_TIMEOUT_S = 2.0
LATENCY_S = {  # simulated upstream latency, so progress is visible
    "verify_identity": (0.2, 0.5), "get_subscription": (0.25, 0.6), "get_contract_status": (0.3, 0.7),
    "get_incident_history": (0.3, 0.8), "search_policies": (0.0, 0.05), "create_handoff_ticket": (0.2, 0.4),
    "update_handoff_ticket": (0.1, 0.3), "execute_action": (0.4, 0.9),
}
ACTION_PREFIX = {"issue_service_credit": "CR", "process_refund": "RF", "schedule_callback": "CB",
                 "reset_2fa": "MFA", "send_payment_link": "PAY"}

_memory_actions: dict[str, str] = {}  # used only when Postgres is unavailable
_memory_tickets: list[dict[str, Any]] = []


@dataclass
class ToolContext:
    session_id: str
    crm: CRM
    customer: Customer | None
    flags: ChaosFlags


@dataclass
class ToolResult:
    name: str
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    data: Any = None


def _writer() -> Callable[[dict[str, Any]], None]:
    try:
        from langgraph.config import get_stream_writer

        return get_stream_writer()
    except Exception:
        return lambda _part: None


def _require(ctx: ToolContext) -> Customer:
    if ctx.customer is None:  # defence in depth: the graph never routes here unverified
        raise PermissionError("identity not verified")
    return ctx.customer


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}•••@{domain}"


# ── implementations ─────────────────────────────────────────────────────────


async def _verify_identity(ctx: ToolContext, identifier: str, code: str | None = None,
                           expected_customer_id: str | None = None) -> dict[str, Any]:
    if code is None:
        customer = ctx.crm.find(identifier)
        if customer is None:
            return {"status": "not_found"}
        return {"status": "code_sent", "customer_id": customer.id, "sent_to": mask_email(customer.email)}
    if expected_customer_id is None:
        return {"status": "no_pending_verification"}
    customer = ctx.crm.get(expected_customer_id)
    if codes_match(customer.otp, code):
        return {"status": "verified", "customer_id": customer.id, "name": customer.name}
    return {"status": "invalid_code"}


async def _get_subscription(ctx: ToolContext) -> dict[str, Any]:
    s = _require(ctx).subscription
    return {
        "tier": s.tier, "status": s.status, "billing_cycle": s.billing_cycle, "seats": s.seats,
        "monthly_fee": s.monthly_fee,
        "last_charge_date": s.last_charge_date.isoformat() if s.last_charge_date else None,
        "last_charge_amount": s.last_charge_amount,
        "renewal_date": s.renewal_date.isoformat() if s.renewal_date else None,
        "payment_status": s.payment_status, "past_due_days": s.past_due_days, "sso_enforced": s.sso_enforced,
    }


async def _get_contract_status(ctx: ToolContext) -> dict[str, Any]:
    c = _require(ctx).contract
    if c is None:
        return {"has_contract": False}
    return {
        "has_contract": True, "contract_id": c.contract_id, "status": c.status, "sla_uptime": c.sla_uptime,
        "end_date": c.end_date.isoformat(), "grace_until": c.grace_until.isoformat(), "auto_renew": c.auto_renew,
        "account_manager": c.account_manager,
    }


async def _get_incident_history(ctx: ToolContext) -> dict[str, Any]:
    customer = _require(ctx)
    return {"window_days": 30, "incidents": [
        {"id": i.id, "date": i.date.isoformat(), "duration_minutes": i.duration_minutes,
         "measured_uptime": i.measured_uptime, "summary": i.summary} for i in customer.incidents]}


async def _search_policies(ctx: ToolContext, query: str, focus: str = "",
                           context: str = "") -> tuple[dict[str, Any], Any]:
    tier = ctx.customer.subscription.tier if ctx.customer else None
    result = await retrieve(query, tier=tier, verified=ctx.customer is not None, focus=focus, context=context,
                            force_keyword=ctx.flags.rag_down)
    _writer()(events.data("retrieval", result.to_part_data()))
    summary = {"mode": result.mode, "tiers": result.tiers, "top_score": round(result.top_score, 3),
               "hits": [{"doc": h.doc_title, "section": h.section_path.split(" › ")[-1], "score": round(h.rerank, 3)}
                        for h in result.hits]}
    return summary, result


async def _create_handoff_ticket(ctx: ToolContext, reason: str, summary: str, urgent: bool = False) -> dict[str, Any]:
    tier = ctx.customer.subscription.tier if ctx.customer else None
    priority, eta = ticket_priority(tier, urgent)
    ticket_id = f"T-{random.randint(10000, 99999)}"
    row = {"id": ticket_id, "session_id": ctx.session_id, "customer_id": ctx.customer.id if ctx.customer else None,
           "reason": reason, "summary": summary, "priority": priority}
    pool = get_pool()
    if pool is not None:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO tickets (id, session_id, customer_id, reason, summary, priority) "
                "VALUES (%(id)s, %(session_id)s, %(customer_id)s, %(reason)s, %(summary)s, %(priority)s)", row)
    else:
        _memory_tickets.append(row)
    return {"ticket_id": ticket_id, "priority": priority, "eta": eta}


async def _update_handoff_ticket(ctx: ToolContext, ticket_id: str, note: str, urgent: bool = False) -> dict[str, Any]:
    """One ticket per conversation: later requests add a note, and urgency can raise (never lower) the priority."""
    tier = ctx.customer.subscription.tier if ctx.customer else None
    wanted, _ = ticket_priority(tier, urgent)
    pool = get_pool()
    if pool is not None:
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT priority FROM tickets WHERE id = %s AND session_id = %s", (ticket_id, ctx.session_id))
            found = cast(dict[str, Any] | None, await cur.fetchone())  # the pool uses dict rows
            if found is None:
                raise ToolError(f"ticket {ticket_id} not found")
            before = found["priority"]
            after = "high" if "high" in (before, wanted) else before
            await conn.execute("UPDATE tickets SET summary = summary || E'\\n' || %s, priority = %s WHERE id = %s",
                               (note, after, ticket_id))
    else:
        row = next((t for t in _memory_tickets if t["id"] == ticket_id and t["session_id"] == ctx.session_id), None)
        if row is None:
            raise ToolError(f"ticket {ticket_id} not found")
        before = row["priority"]
        after = "high" if "high" in (before, wanted) else before
        row.update(summary=f"{row['summary']}\n{note}", priority=after)
    eta = ticket_priority(tier, after == "high")[1]
    return {"ticket_id": ticket_id, "priority": after, "eta": eta, "updated": True, "raised": after != before}


async def _execute_action(ctx: ToolContext, action: str, params: dict[str, Any]) -> dict[str, Any]:
    customer = _require(ctx)
    key = hashlib.sha256(f"{ctx.session_id}|{customer.id}|{action}|{json.dumps(params, sort_keys=True)}"
                         .encode()).hexdigest()[:32]
    reference = f"{ACTION_PREFIX.get(action, 'ACT')}-{key[:6].upper()}"
    pool = get_pool()
    if pool is not None:
        async with pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO actions_log (idempotency_key, session_id, customer_id, action, params, reference_id) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (idempotency_key) DO NOTHING RETURNING reference_id",
                (key, ctx.session_id, customer.id, action, Jsonb(params), reference))
            created = await cur.fetchone() is not None
    else:
        created = key not in _memory_actions
        _memory_actions.setdefault(key, reference)
    return {"status": "completed" if created else "already_completed", "reference_id": reference,
            "action": action, "params": params}


IMPLS: dict[str, Callable[..., Awaitable[Any]]] = {
    "verify_identity": _verify_identity, "get_subscription": _get_subscription,
    "get_contract_status": _get_contract_status, "get_incident_history": _get_incident_history,
    "search_policies": _search_policies, "create_handoff_ticket": _create_handoff_ticket,
    "update_handoff_ticket": _update_handoff_ticket, "execute_action": _execute_action,
}


# ── executor ────────────────────────────────────────────────────────────────


def _describe(exc: BaseException, timeout_s: float) -> str:
    if isinstance(exc, TimeoutError):
        return f"timed out after {timeout_s:.1f}s"
    if isinstance(exc, CircuitOpenError):
        return "service temporarily unavailable (circuit open)"
    return f"{type(exc).__name__}: {exc}"


async def _inject_chaos(name: str, flags: ChaosFlags, timeout_s: float) -> None:
    if name not in ACCOUNT_TOOLS:
        return
    if flags.tool_timeout:
        await asyncio.sleep(timeout_s + 1)  # exceeds the per-attempt timeout
    if flags.tool_error:
        raise ToolError("upstream account service returned 503 (chaos)")


async def run_tool(name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    write = _writer()
    call_id = f"call_{uuid.uuid4().hex[:10]}"
    shown = {k: ("••••••" if k == "code" and v else v) for k, v in args.items() if k != "expected_customer_id"}
    write(events.tool_input(call_id, name, shown, TITLES.get(name, name)))
    timeout_s = TIMEOUT_S.get(name, DEFAULT_TIMEOUT_S)
    scale = float(os.getenv("TOOL_LATENCY_SCALE", "1"))
    circuit = breaker(name)

    async def attempt() -> Any:
        async with asyncio.timeout(timeout_s):
            await _inject_chaos(name, ctx.flags, timeout_s)
            low, high = LATENCY_S.get(name, (0.1, 0.3))
            await asyncio.sleep(random.uniform(low, high) * scale)
            return await IMPLS[name](ctx, **args)

    async def on_retry(attempt_no: int, exc: BaseException) -> None:
        write(events.tool_progress(call_id, {"status": "retrying", "attempt": attempt_no + 1,
                                             "reason": _describe(exc, timeout_s)}))

    async with span(f"execute_tool {name}", "tool", **{"gen_ai.tool.name": name, "gen_ai.tool.call.id": call_id,
                                                        "gen_ai.tool.call.arguments": shown}) as rec:
        try:
            circuit.check()
            write(events.tool_progress(call_id, {"status": "running"}))
            result = await retry_async(attempt, attempts=2 if name in READ_ONLY else 1, on_retry=on_retry)
        except Exception as exc:
            if not isinstance(exc, CircuitOpenError):
                circuit.failure()
            message = _describe(exc, timeout_s)
            rec["status"] = "error"
            rec["attrs"].update({"error.type": type(exc).__name__, "error.message": message, "breaker": circuit.state})
            write(events.tool_error(call_id, message))
            return ToolResult(name, False, error=message)
        circuit.success()
        output, data = result if isinstance(result, tuple) else (result, None)
        rec["attrs"]["output"] = output
        write(events.tool_output(call_id, output))
        return ToolResult(name, True, output=output, data=data)
