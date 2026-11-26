"""Policy-as-code: eligibility for every simulated action, mirroring the policy documents.

The LLM may *propose* an action, but only these rules decide whether it is allowed and with
which parameters (amounts are computed here, never taken from model output).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .crm import Customer

ACTIONS = ("issue_service_credit", "process_refund", "schedule_callback", "reset_2fa", "send_payment_link")
CREDIT_CLAIM_WINDOW_DAYS = 30
SUPPORT_CREDIT_LIMIT = 5000.0
PRO_UPTIME_TARGET = 99.9


@dataclass
class Eligibility:
    action: str
    eligible: bool
    reason: str
    params: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    policy_refs: list[str] = field(default_factory=list)
    alternative: str | None = None  # e.g. "schedule_callback" when the account manager must handle it


def _credit_pct(tier: str, uptime: float, commitment: float) -> float:
    if tier == "enterprise":
        if uptime < 99.0:
            return 0.50
        if uptime < 99.9:
            return 0.25
        return 0.10 if uptime < commitment else 0.0
    if uptime < 99.0:
        return 0.25
    return 0.10 if uptime < commitment else 0.0


def service_credit(c: Customer, today: date) -> Eligibility:
    tier = c.subscription.tier
    refs = ["sla-and-service-credits"]
    if tier == "free":
        return Eligibility("issue_service_credit", False, "The Free plan has no uptime commitment, so it is not "
                           "eligible for service credits.", policy_refs=refs)
    if tier == "enterprise" and (c.contract is None or c.contract.status == "expired"):
        return Eligibility("issue_service_credit", False, "There is no active Enterprise contract.", policy_refs=refs,
                           alternative="schedule_callback")
    commitment = c.contract.sla_uptime if (tier == "enterprise" and c.contract) else PRO_UPTIME_TARGET
    window_start = today - timedelta(days=CREDIT_CLAIM_WINDOW_DAYS)
    candidates = [i for i in c.incidents if i.date >= window_start and i.measured_uptime < commitment]
    if not candidates:
        return Eligibility("issue_service_credit", False, f"No incident in the last {CREDIT_CLAIM_WINDOW_DAYS} days "
                           f"brought monthly uptime below the {commitment}% commitment.", policy_refs=refs)
    incident = min(candidates, key=lambda i: i.measured_uptime)
    pct = _credit_pct(tier, incident.measured_uptime, commitment)
    amount = round(min(pct, 0.50) * c.subscription.monthly_fee, 2)
    params = {"incident_id": incident.id, "measured_uptime": incident.measured_uptime, "commitment": commitment,
              "credit_pct": pct, "amount": amount, "currency": "USD"}
    if amount > SUPPORT_CREDIT_LIMIT:
        reason = (f"A ${amount:,.2f} credit exceeds the ${SUPPORT_CREDIT_LIMIT:,.0f} support limit and needs "
                  "account-manager review.")
        return Eligibility("issue_service_credit", False, reason, params, policy_refs=refs,
                           alternative="schedule_callback")
    return Eligibility(
        "issue_service_credit", True,
        f"Measured uptime was {incident.measured_uptime}% against a {commitment}% commitment ({incident.id}).",
        params,
        summary=f"Issue a {int(pct * 100)}% service credit of ${amount:,.2f} on the next invoice for {incident.id}.",
        policy_refs=refs,
    )


def refund(c: Customer, today: date) -> Eligibility:
    s = c.subscription
    refs = ["refund-policy"]
    if s.tier == "free":
        return Eligibility("process_refund", False, "The Free plan has no charges to refund.", policy_refs=refs)
    if s.tier == "enterprise":
        return Eligibility("process_refund", False, "Enterprise refunds are handled by the account manager.",
                           policy_refs=refs, alternative="schedule_callback")
    if s.last_charge_date is None:
        return Eligibility("process_refund", False, "There is no recent charge.", policy_refs=refs)
    age = (today - s.last_charge_date).days
    if s.billing_cycle == "monthly":
        if age > 14:
            return Eligibility("process_refund", False, f"The last charge was {age} days ago; monthly refunds must be "
                               "requested within 14 days.", policy_refs=refs)
        amount = s.last_charge_amount
    else:
        if age > 30:
            return Eligibility("process_refund", False, f"The annual charge was {age} days ago; annual refunds must be "
                               "requested within 30 days.", policy_refs=refs)
        unused_months = max(0, 12 - (age // 30) - 1)
        amount = round(s.last_charge_amount * unused_months / 12, 2)
    params = {"charge_date": s.last_charge_date.isoformat(), "amount": amount, "currency": "USD"}
    return Eligibility("process_refund", True, f"The charge was {age} days ago, inside the refund window.", params,
                       summary=f"Refund ${amount:,.2f} for the charge on {s.last_charge_date:%b %d, %Y} to the "
                               "original payment method (5–10 business days).", policy_refs=refs)


def callback(c: Customer, today: date) -> Eligibility:
    if c.subscription.tier == "free":
        return Eligibility("schedule_callback", False, "Callbacks are available on Pro and Enterprise plans.",
                           policy_refs=["support-hours-and-escalation"])
    when = today + timedelta(days=1)
    while when.weekday() >= 5:  # next business day
        when += timedelta(days=1)
    enterprise = c.subscription.tier == "enterprise" and c.contract is not None
    who = c.contract.account_manager if (enterprise and c.contract) else "a Pro support specialist"
    params = {"with": who, "date": when.isoformat()}
    return Eligibility("schedule_callback", True, "Callbacks are scheduled for the next business day.", params,
                       summary=f"Schedule a callback with {who} on {when:%A, %b %d}.",
                       policy_refs=["enterprise-contracts-and-renewals", "support-hours-and-escalation"])


def reset_2fa(c: Customer, today: date) -> Eligibility:
    refs = ["account-security-and-2fa"]
    if c.subscription.tier == "enterprise" and c.subscription.sso_enforced:
        return Eligibility("reset_2fa", False, "SSO is enforced on this workspace, so two-factor authentication is "
                           "managed by your identity provider and Support cannot reset it.", policy_refs=refs)
    return Eligibility("reset_2fa", True, "Verified owner of a Free or Pro account.", {},
                       summary="Reset two-factor authentication; you'll set up a new authenticator at next sign-in.",
                       policy_refs=refs)


def payment_link(c: Customer, today: date) -> Eligibility:
    refs = ["failed-payments-and-grace-period"]
    if c.subscription.payment_status not in ("failed", "past_due") and c.subscription.status != "past_due":
        return Eligibility("send_payment_link", False, "There is no failed payment on the account.", policy_refs=refs)
    return Eligibility("send_payment_link", True, f"The account is {c.subscription.past_due_days} days past due.",
                       {"to": c.email}, summary=f"Email a secure payment-update link to {c.email}.", policy_refs=refs)


_RULES = {"issue_service_credit": service_credit, "process_refund": refund, "schedule_callback": callback,
          "reset_2fa": reset_2fa, "send_payment_link": payment_link}


def evaluate(action: str, customer: Customer, today: date | None = None) -> Eligibility:
    if action not in _RULES:
        return Eligibility(action, False, f"Unknown action '{action}'.")
    return _RULES[action](customer, today or date.today())


def ticket_priority(tier: str | None, urgent: bool) -> tuple[str, str]:
    """Handoff tickets are prioritised by plan and severity (support-hours-and-escalation, "Response times by plan").

    Urgent means a service problem or an explicit request for urgency. Response targets never exceed the plan:
    Enterprise P1 1 hour / P2 4 hours; Pro 24 hours on weekdays, with high-priority tickets handled first.
    """
    if tier == "enterprise":
        return ("high", "within 1 hour") if urgent else ("normal", "within 4 hours")
    if tier == "pro":
        return ("high", "within 24 hours, ahead of normal tickets") if urgent else ("normal", "within 24 hours")
    return "normal", "by email within 2 business days"
