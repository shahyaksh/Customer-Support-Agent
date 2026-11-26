from app.config import Settings
from app.rag.gate import retrieval_decision

S = Settings(tau_rerank_low=0.15, tau_rerank_high=0.6, tau_answerable=0.5)


def test_no_relevant_policy_escalates_even_if_the_judge_is_lukewarm() -> None:
    assert retrieval_decision(0.0, 0.55, S) == "escalate"  # indemnification case from evals


def test_a_very_confident_judge_can_rescue_a_low_rerank_score() -> None:
    assert retrieval_decision(0.05, 0.9, S) == "caveat"


def test_strong_evidence_answers() -> None:
    assert retrieval_decision(0.9, 0.9, S) == "answer"
    assert retrieval_decision(0.9, None, S) == "answer"


def test_mid_evidence_needs_the_judge_to_answer() -> None:
    assert retrieval_decision(0.4, 0.7, S) == "answer"
    assert retrieval_decision(0.4, 0.3, S) == "caveat"
