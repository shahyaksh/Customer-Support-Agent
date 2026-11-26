"""List prices (USD per 1M tokens) for the cost estimate. Free tiers bill $0; the drawer shows both.

Sources (checked 2026-11-26): console.groq.com/docs/models (gpt-oss), aistudio.google.com/docs/pricing
(Gemini Flash-Lite, Decision 1). Cached-input rates per provider docs / LiteLLM price map.
"""

from __future__ import annotations

# model: (input, cached_input, output)
PRICES: dict[str, tuple[float, float, float]] = {
    "openai/gpt-oss-120b": (0.15, 0.075, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.0375, 0.30),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "gemini-3.1-flash-lite": (0.25, 0.025, 1.50),
    "gemini-decision-1": (0.10, 0.10, 0.0),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
    price_in, price_cached, price_out = PRICES.get(model, (0.0, 0.0, 0.0))
    uncached = max(0, input_tokens - cached_tokens)
    return round((uncached * price_in + cached_tokens * price_cached + output_tokens * price_out) / 1e6, 8)
