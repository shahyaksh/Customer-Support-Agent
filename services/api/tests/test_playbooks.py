from app.agent.playbooks import choose_intent, playbook_for


def test_confident_intent_wins() -> None:
    assert choose_intent({"refund": 0.9, "billing": 0.05}, 0.5) == "refund"


def test_ambiguous_top_two_are_merged_without_an_action() -> None:
    label = choose_intent({"security": 0.395, "renewal": 0.271, "account_status": 0.268}, 0.5)
    assert label == "security+renewal"
    pb = playbook_for(label)
    assert pb is not None and pb.action is None and pb.needs_account
    assert set(pb.tools) == {"get_subscription", "get_contract_status", "search_policies"}
    assert "grace period" in pb.focus and "two-factor" in pb.focus


def test_no_intent_when_mass_is_too_low() -> None:
    assert choose_intent({"refund": 0.2, "billing": 0.15}, 0.5) is None
