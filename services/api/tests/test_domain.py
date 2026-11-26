from datetime import date

from app.crm import CRM
from app.otp import (
    codes_match,
    digits_in,
    extract_code,
    extract_code_after_identifiers,
    extract_identifier,
    spoken_to_digits,
    strip_credentials,
)
from app.policy_rules import evaluate

TODAY = date(2026, 11, 26)
crm = CRM.load()


def test_relative_dates_resolve_against_today() -> None:
    bob = crm.get("cus_bob", TODAY)
    assert bob.subscription.last_charge_date == date(2026, 11, 21)
    dan = crm.get("cus_dan", TODAY)
    assert dan.contract is not None and dan.contract.status == "grace_period"


def test_find_by_email_or_account_number() -> None:
    assert crm.find("Carol@Northwind.example").id == "cus_carol"  # type: ignore[union-attr]
    assert crm.find("ac 1042").id == "cus_carol"  # type: ignore[union-attr]
    assert crm.find("nobody@example.com") is None


def test_code_extraction_typed_and_spoken() -> None:
    assert extract_code("my code is 427199") == "427199"
    assert extract_code("427-199") == "427199"
    assert extract_code("four two seven one nine nine") == "427199"
    assert extract_code("four two seven, double one five") == "427115"  # "double one" = 1 1
    assert extract_code("four two seven, double one five six") is None  # 7 digits: not a code
    assert extract_code("six one five oh three two") == "615032"
    assert extract_code("I was charged $245 last week") is None


def test_identifier_extraction() -> None:
    assert extract_identifier("it's carol@northwind.example") == "carol@northwind.example"
    assert extract_identifier("carol at northwind dot example") == "carol@northwind.example"
    assert extract_identifier("my account is AC-1042") == "AC-1042"
    assert extract_identifier("account a c one zero four two") == "AC-1042"
    assert spoken_to_digits("double five") == "5 5"


def test_codes_match_is_exact() -> None:
    assert codes_match("427199", "427199")
    assert not codes_match("427199", "427198")


def test_enterprise_sla_credit_is_computed_by_policy() -> None:
    e = evaluate("issue_service_credit", crm.get("cus_carol", TODAY), TODAY)
    assert e.eligible and e.params["credit_pct"] == 0.25 and e.params["amount"] == 1200.0


def test_free_plan_gets_no_sla_credit() -> None:
    e = evaluate("issue_service_credit", crm.get("cus_alice", TODAY), TODAY)
    assert not e.eligible and "Free plan" in e.reason


def test_pro_monthly_refund_window() -> None:
    e = evaluate("process_refund", crm.get("cus_bob", TODAY), TODAY)
    assert e.eligible and e.params["amount"] == 245.0
    e_late = evaluate("process_refund", crm.get("cus_bob", date(2026, 12, 20)), date(2026, 12, 20))
    assert e_late.eligible  # dates are relative, so the scenario stays valid on any day


def test_sso_enforced_enterprise_cannot_reset_2fa() -> None:
    assert not evaluate("reset_2fa", crm.get("cus_carol", TODAY), TODAY).eligible
    assert evaluate("reset_2fa", crm.get("cus_bob", TODAY), TODAY).eligible


def test_callback_goes_to_account_manager_on_next_business_day() -> None:
    e = evaluate("schedule_callback", crm.get("cus_dan", date(2026, 11, 27)), date(2026, 11, 27))  # a Friday
    assert e.eligible and e.params["with"] == "Maya Fischer" and e.params["date"] == "2026-11-30"  # Monday


def test_past_due_gets_payment_link() -> None:
    assert evaluate("send_payment_link", crm.get("cus_eve", TODAY), TODAY).eligible
    assert not evaluate("send_payment_link", crm.get("cus_bob", TODAY), TODAY).eligible


def test_identifier_digits_never_merge_into_the_code() -> None:
    assert extract_code("AC-5390 771405") is None  # one 10-digit run on its own…
    assert extract_code_after_identifiers("AC-5390 771405") == "771405"  # …so identifiers are stripped first
    assert extract_code_after_identifiers("dan@okaforlogistics.example 338271") == "338271"
    assert extract_identifier("AC-5390 771405") == "AC-5390"


def test_strip_credentials_keeps_the_question() -> None:
    q = strip_credentials("Can I get a refund for this month's charge? My account is AC-2088 and my code is 615032")
    assert "2088" not in q and "615032" not in q and q.startswith("Can I get a refund for this month's charge?")


def test_real_nova3_transcripts_of_spoken_credentials() -> None:
    """Captured from Deepgram Aura-2 → Nova-3 on the phrase 'account A C two zero eight eight, code six one five…'."""
    smart = "Hi, I need a refund. My account is a C2088, and my code is 615032"
    plain = "hi i need a refund my account is a c two zero eight eight and my code is six one five zero three two"
    for transcript in (smart, plain):
        assert extract_identifier(transcript) == "AC-2088"
        assert extract_code_after_identifiers(transcript) == "615032"


def test_digits_in_ignores_identifiers() -> None:
    assert digits_in("four two seven") == "427"
    assert digits_in("account AC-1042, code 42") == "42"
