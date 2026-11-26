"""Structure-aware chunking for markdown policy documents.

Choices (documented in the README):
* split on H2/H3 first, so a chunk is one policy clause with its conditions and exceptions;
* recursively split only sections longer than ~350 tokens (50-token overlap), never inside a table;
* a section can narrow its tiers with ``<!-- tiers: pro, enterprise -->`` under its heading;
* the *embedded* text gets a breadcrumb + tier header (contextual chunk header); the stored
  ``content`` stays clean for citations.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import frontmatter
import tiktoken
from langchain_text_splitters import RecursiveCharacterTextSplitter

MAX_TOKENS = 350
OVERLAP_TOKENS = 50
_TIERS_RE = re.compile(r"<!--\s*tiers:\s*([a-z,\s]+?)\s*-->", re.I)
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
_ENC = tiktoken.get_encoding("cl100k_base")


@dataclass
class Chunk:
    id: str
    doc_id: str
    doc_title: str
    section_path: str
    tiers: list[str]
    content: str
    embed_text: str
    version: str | None = None
    effective_date: date | None = None
    category: str | None = None
    meta: dict = field(default_factory=dict)


def n_tokens(text: str) -> int:
    return len(_ENC.encode(text))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def _parse_tiers(raw: str) -> list[str]:
    return sorted({t.strip().lower() for t in raw.split(",") if t.strip()})


def _split_long(text: str) -> list[str]:
    """Split an over-long section on paragraph boundaries, keeping markdown tables whole."""
    if n_tokens(text) <= MAX_TOKENS:
        return [text]
    blocks = re.split(r"\n\s*\n", text)
    splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name="cl100k_base", chunk_size=MAX_TOKENS, chunk_overlap=OVERLAP_TOKENS
    )
    pieces: list[str] = []
    buf = ""
    for block in blocks:
        is_table = block.lstrip().startswith("|")
        candidate = f"{buf}\n\n{block}".strip() if buf else block
        if n_tokens(candidate) <= MAX_TOKENS:
            buf = candidate
            continue
        if buf:
            pieces.append(buf)
        buf = ""
        if is_table or n_tokens(block) <= MAX_TOKENS:
            buf = block  # tables are never split, even if long
        else:
            pieces.extend(splitter.split_text(block))
    if buf:
        pieces.append(buf)
    return pieces


def chunk_document(path: Path) -> list[Chunk]:
    post = frontmatter.load(path)
    meta = post.metadata
    doc_id = str(meta["doc_id"])
    title = str(meta.get("title") or doc_id)
    raw_tiers = meta.get("applies_to_tiers")
    doc_tiers = _parse_tiers(",".join(str(t) for t in raw_tiers) if isinstance(raw_tiers, list) else "all")
    eff = meta.get("effective_date")
    effective = eff if isinstance(eff, date) else (date.fromisoformat(str(eff)) if eff else None)

    sections: list[tuple[list[str], list[str], list[str]]] = []  # (heading path, tiers, lines)
    h2: str | None = None
    h3: str | None = None
    h2_tiers: list[str] = doc_tiers
    current = {"path": [title], "tiers": doc_tiers, "lines": []}

    def flush() -> None:
        body = "\n".join(current["lines"]).strip()
        if body:
            sections.append((list(current["path"]), list(current["tiers"]), [body]))

    for line in post.content.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            level, text = len(match.group(1)), match.group(2).strip()
            if level == 1:
                continue  # document title; already in the breadcrumb
            flush()
            if level == 2:
                h2, h3, h2_tiers = text, None, doc_tiers
                current = {"path": [title, h2], "tiers": doc_tiers, "lines": []}
            else:
                h3 = text
                current = {"path": [title, *( [h2] if h2 else [] ), h3], "tiers": h2_tiers, "lines": []}
            continue
        tiers_match = _TIERS_RE.search(line)
        if tiers_match:
            current["tiers"] = _parse_tiers(tiers_match.group(1))
            if h3 is None:
                h2_tiers = current["tiers"]  # subsections inherit the H2 override
            continue
        current["lines"].append(line)
    flush()

    chunks: list[Chunk] = []
    for path_parts, tiers, (body,) in sections:
        breadcrumb = " › ".join(path_parts)
        # Section-only slug (titles are long and shared) + a short hash of the full path for uniqueness.
        section_slug = _slug(" ".join(path_parts[1:]) or "intro")[:40]
        digest = hashlib.sha1(breadcrumb.encode()).hexdigest()[:6]
        for i, piece in enumerate(_split_long(body)):
            tier_label = "all plans" if tiers == ["all"] else ", ".join(t.capitalize() for t in tiers)
            chunks.append(
                Chunk(
                    id=f"{doc_id}#{section_slug}-{digest}-{i}",
                    doc_id=doc_id,
                    doc_title=title,
                    section_path=breadcrumb,
                    tiers=tiers,
                    content=piece,
                    embed_text=f"{breadcrumb}\nApplies to: {tier_label}\n\n{piece}",
                    version=str(meta.get("version")) if meta.get("version") else None,
                    effective_date=effective,
                    category=str(meta["category"]) if meta.get("category") else None,
                )
            )
    return chunks


def chunk_corpus(directory: Path) -> list[Chunk]:
    out: list[Chunk] = []
    for path in sorted(directory.glob("*.md")):
        out.extend(chunk_document(path))
    return out
