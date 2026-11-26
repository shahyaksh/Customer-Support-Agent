from app.config import DATA_DIR
from app.rag.chunking import MAX_TOKENS, chunk_corpus, n_tokens

CHUNKS = chunk_corpus(DATA_DIR / "policies")


def test_chunk_ids_are_unique() -> None:
    ids = [c.id for c in CHUNKS]
    assert len(ids) == len(set(ids))


def test_section_tier_overrides_apply() -> None:
    sla = {c.section_path.split(" › ")[-1]: c.tiers for c in CHUNKS if c.doc_id == "sla-and-service-credits"}
    assert sla["Free plan"] == ["free"]
    assert sla["Enterprise plan uptime commitment and credits"] == ["enterprise"]
    assert sla["How to claim a credit"] == ["enterprise", "pro"]
    assert sla["Exclusions"] == ["all"]


def test_tables_are_never_split() -> None:
    enterprise = next(c for c in CHUNKS if c.section_path.endswith("Enterprise plan uptime commitment and credits"))
    assert "| Below 99.9% but at least 99.0% | 25% of the monthly fee |" in enterprise.content
    assert "| Below 99.0% | 50% of the monthly fee |" in enterprise.content


def test_embed_text_has_breadcrumb_and_tiers_but_content_is_clean() -> None:
    c = next(c for c in CHUNKS if c.section_path.endswith("Pro monthly billing"))
    assert c.embed_text.startswith("Refund Policy › Pro monthly billing\nApplies to: Pro")
    assert "<!--" not in c.content and "Applies to" not in c.content


def test_chunks_respect_token_budget() -> None:
    assert all(n_tokens(c.content) <= MAX_TOKENS for c in CHUNKS)
