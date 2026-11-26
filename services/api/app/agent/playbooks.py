"""Intent playbooks: the minimum tool chain per intent, the action it can lead to, and a retrieval focus.

The focus phrase is appended to the user's question before hybrid search + reranking. Measured on the
corpus: for "are we owed service credits for last week's outage" the Enterprise SLA section's rerank
score rose from 0.024 (raw question) to 0.889 (with the sla_credit focus).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Playbook:
    tools: tuple[str, ...]
    needs_account: bool
    action: str | None = None
    action_mode: str = "offer"  # "offer": propose or explain ineligibility · "if_eligible": propose silently if allowed
    focus: str = ""


PLAYBOOKS: dict[str, Playbook] = {
    "sla_credit": Playbook(
        ("get_subscription", "get_contract_status", "get_incident_history", "search_policies"), True,
        "issue_service_credit", "offer", "SLA service credit eligibility, uptime commitment, outage credit percentage"),
    "refund": Playbook(("get_subscription", "search_policies"), True, "process_refund", "offer",
                       "refund eligibility window for monthly and annual billing"),
    "renewal": Playbook(("get_subscription", "get_contract_status", "search_policies"), True, "schedule_callback",
                        "offer", "Enterprise contract expiry, grace period and renewal with the account manager"),
    "billing": Playbook(("get_subscription", "search_policies"), True, "send_payment_link", "if_eligible",
                        "invoices, billing cycles, payment methods, failed payments and past-due accounts"),
    "security": Playbook(("get_subscription", "search_policies"), True, "reset_2fa", "if_eligible",
                         "two-factor authentication reset, SSO and identity verification"),
    "account_status": Playbook(("get_subscription", "get_contract_status", "search_policies"), True,
                               "send_payment_link", "if_eligible",
                               "account status, past-due restrictions, read-only workspace and contract state"),
    "plan_question": Playbook(("search_policies",), False, focus="plan features, limits, pricing and upgrades"),
    "policy_question": Playbook(("search_policies",), False),
}


def playbook_for(label: str | None) -> Playbook | None:
    """A single intent ("refund") or a merged ambiguous pair ("security+renewal").

    Merged playbooks gather facts for both readings but never take an action: an ambiguous request is
    answered, not acted on.
    """
    if not label:
        return None
    names = [n for n in label.split("+") if n in PLAYBOOKS]
    if not names:
        return None
    if len(names) == 1:
        return PLAYBOOKS[names[0]]
    books = [PLAYBOOKS[n] for n in names]
    tools = tuple(dict.fromkeys(t for b in books for t in b.tools))
    return Playbook(tools, any(b.needs_account for b in books), None, "offer",
                    "; ".join(b.focus for b in books if b.focus))


def choose_intent(intent_p: dict[str, float], tau: float) -> str | None:
    """Top intent if confident; the top two merged if together they clear the bar; else None (use the planner)."""
    ranked = sorted(((k, v) for k, v in intent_p.items() if k in PLAYBOOKS), key=lambda kv: kv[1], reverse=True)
    if not ranked:
        return None
    (top, p1), rest = ranked[0], ranked[1:]
    if p1 >= tau:
        return top
    if rest and p1 + rest[0][1] >= tau:
        return f"{top}+{rest[0][0]}"
    return None
