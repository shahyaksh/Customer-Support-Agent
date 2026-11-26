"""Runtime settings, read from env vars (and the repo-root .env during development)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_DIR = Path(__file__).resolve().parents[1]  # services/api
# In the repo: services/api → repo root. In the container the app lives at /app, which has no grandparent.
REPO_ROOT = SERVICE_DIR.parents[1] if len(SERVICE_DIR.parents) > 1 else SERVICE_DIR
DATA_DIR = SERVICE_DIR / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(REPO_ROOT / ".env", SERVICE_DIR / ".env"), extra="ignore")

    # providers (a provider is skipped when its key is empty)
    groq_api_key: str = ""
    google_api_key: str = ""

    # ordered model chains "provider:model,…"; entries whose provider has no key are skipped
    planner_models: str = "gemini:gemini-3.5-flash-lite,groq:openai/gpt-oss-20b,gemini:gemini-3.1-flash-lite"
    answer_models: str = (
        "groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,gemini:gemini-3.5-flash-lite,gemini:gemini-3.1-flash-lite"
    )
    decision_model: str = "gemini-decision-1"
    # Decision 1 free-tier limits (AI Studio → Rate limits). A client-side budget routes around them; see quota.py
    decision_rpm: int = 200
    decision_tpm: int = 50_000
    decision_rpd: int = 10_000
    quota_share: float = 0.9            # share of each limit this instance uses (evals/another instance share the key)
    support_check_share: float = 0.7    # grounding checks yield to routing/injection judgments beyond this
    decision_max_wait_s: float = 1.0    # wait this long for budget, then degrade (the eval runner waits longer)
    llm_timeout_s: float = 12.0
    first_token_timeout_chat_s: float = 8.0
    first_token_timeout_voice_s: float = 3.0  # usually ~1 s; a hung free-tier call fails over sooner

    database_url: str = "postgresql://support:support@localhost:5432/support"
    database_url_direct: str = ""
    allowed_origins: str = "http://localhost:3000"

    # voice: the brain's own pipeline over Deepgram Flux (speech-to-text) and Aura-2 (text-to-speech); see voice.py
    deepgram_api_key: str = ""
    # Flux decides end-of-turn from meaning, not silence: on a measured utterance Nova-3 split one sentence
    # into 3 turns (cutting "and my code is…" off the account number); Flux produced 2 natural turns.
    deepgram_listen_model: str = "flux-general-en"  # a Flux model: the pipeline uses its v2 turn events
    deepgram_eot_threshold: float = 0.7             # higher = more patient (0.85 → fewer split turns, ~1 s slower)
    deepgram_tts_model: str = "aura-2-thalia-en"
    voice_max_seconds: int = 600  # set to 290 on Vercel: a WebSocket can't outlive the 300 s function limit
    rate_limit_per_minute: int = 30

    # gates (calibrated in evals/; see README)
    tau_injection: float = 0.6
    tau_offtopic: float = 0.6
    tau_human: float = 0.6
    tau_intent: float = 0.5
    tau_rerank_low: float = 0.15
    tau_rerank_high: float = 0.6
    tau_answerable: float = 0.5
    tau_grounded: float = 0.6
    tau_approve: float = 0.7

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
