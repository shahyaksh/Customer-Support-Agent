"""Retrieval confidence gate.

Evals (evals/results.md) drove the design: with intent-expanded queries the cross-encoder separates
answerable from unanswerable questions cleanly, so the top rerank score is the primary escalation
signal. Gemini Decision 1's calibrated `answerable` probability (judged *with* the account facts)
then decides between a direct answer and a caveated one, and can rescue a low rerank score only
when it is very confident.
"""

from __future__ import annotations

from typing import Literal

from ..config import Settings

Decision = Literal["answer", "caveat", "escalate"]
RESCUE = 0.85  # answerable needed to override a below-floor rerank score


def retrieval_decision(top_score: float, answerable: float | None, s: Settings, *,
                       followup: bool = False) -> Decision:
    """answer: strong evidence · caveat: answer but offer a human · escalate: don't answer from docs.

    ``followup``: the message only makes sense with the conversation ("the forty-nine dollar one"). The
    cross-encoder scores (question, passage) pairs and can't read that context, while Decision 1 judged
    ``answerable`` with it, so a rescued follow-up is answered rather than hedged with a human offer.
    """
    if top_score < s.tau_rerank_low:
        if answerable is not None and answerable >= RESCUE:
            return "answer" if followup else "caveat"
        return "escalate"
    if answerable is None:
        return "answer" if top_score >= s.tau_rerank_high else "caveat"
    if top_score >= s.tau_rerank_high:
        return "answer" if answerable >= s.tau_answerable / 2 else "caveat"
    return "answer" if answerable >= s.tau_answerable else "caveat"
