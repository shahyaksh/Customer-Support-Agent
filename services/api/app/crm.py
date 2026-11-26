"""Mock CRM backed by data/crm_seed.json. Dates are stored as offsets and resolved per call."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .otp import normalize_identifier


@dataclass(frozen=True)
class Subscription:
    tier: str
    status: str
    billing_cycle: str | None
    seats: int
    monthly_fee: float
    last_charge_date: date | None
    last_charge_amount: float
    renewal_date: date | None
    payment_status: str
    past_due_days: int
    sso_enforced: bool


@dataclass(frozen=True)
class Contract:
    contract_id: str
    status: str  # active | grace_period | expired (derived from dates)
    sla_uptime: float
    start_date: date
    end_date: date
    grace_until: date
    auto_renew: bool
    account_manager: str


@dataclass(frozen=True)
class Incident:
    id: str
    date: date
    duration_minutes: int
    measured_uptime: float
    summary: str


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    company: str | None
    email: str
    account_number: str
    otp: str
    scenario: str
    subscription: Subscription
    contract: Contract | None
    incidents: tuple[Incident, ...]


def _offset(today: date, days: int | None, *, past: bool = False) -> date | None:
    if days is None:
        return None
    return today - timedelta(days=days) if past else today + timedelta(days=days)


class CRM:
    def __init__(self, raw: dict[str, Any]) -> None:
        self._raw: dict[str, dict[str, Any]] = {c["id"]: c for c in raw["customers"]}

    @classmethod
    def load(cls, path: Path = DATA_DIR / "crm_seed.json") -> CRM:
        return cls(json.loads(path.read_text()))

    def get(self, customer_id: str, today: date | None = None) -> Customer:
        today = today or date.today()
        c = self._raw[customer_id]
        s = c["subscription"]
        sub = Subscription(
            tier=s["tier"], status=s["status"], billing_cycle=s["billing_cycle"], seats=s["seats"],
            monthly_fee=float(s["monthly_fee"]),
            last_charge_date=_offset(today, s["last_charge_days_ago"], past=True),
            last_charge_amount=float(s["last_charge_amount"]),
            renewal_date=_offset(today, s["renewal_in_days"]), payment_status=s["payment_status"],
            past_due_days=int(s["past_due_days"]), sso_enforced=bool(s["sso_enforced"]),
        )
        contract = None
        if k := c.get("contract"):
            end = today + timedelta(days=k["end_in_days"])
            grace_until = end + timedelta(days=k["grace_days"])
            status = "active" if end >= today else ("grace_period" if today <= grace_until else "expired")
            contract = Contract(
                contract_id=k["contract_id"], status=status, sla_uptime=float(k["sla_uptime"]),
                start_date=today - timedelta(days=k["start_days_ago"]), end_date=end, grace_until=grace_until,
                auto_renew=bool(k["auto_renew"]), account_manager=k["account_manager"],
            )
        incidents = tuple(
            Incident(id=i["id"], date=today - timedelta(days=i["days_ago"]), duration_minutes=i["duration_minutes"],
                     measured_uptime=float(i["measured_uptime"]), summary=i["summary"])
            for i in c.get("incidents", [])
        )
        return Customer(
            id=c["id"], name=c["name"], company=c.get("company"), email=c["email"],
            account_number=c["account_number"], otp=c["otp"], scenario=c["scenario"],
            subscription=sub, contract=contract, incidents=incidents,
        )

    def find(self, identifier: str) -> Customer | None:
        key = normalize_identifier(identifier)
        for c in self._raw.values():
            if key in (c["email"].lower(), c["account_number"].upper()):
                return self.get(c["id"])
        return None

    def personas(self) -> list[dict[str, Any]]:
        """Demo cheat-sheet (mock data only: these codes are not secrets)."""
        return [
            {"name": c["name"], "company": c.get("company"), "tier": c["subscription"]["tier"],
             "email": c["email"], "account_number": c["account_number"], "code": c["otp"],
             "scenario": c["scenario"]}
            for c in self._raw.values()
        ]
