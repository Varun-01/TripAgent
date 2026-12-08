"""Settings loaded from environment variables (and a local .env file)."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_AGENT_ITERATIONS = 15
DEFAULT_MAX_WEB_SEARCHES = 3  # per research request; each search is billed on top of tokens

# Models that accept the server-side refusal fallback (beta). On these, a request
# a safety classifier declines is retried on another model inside the same call.
# Others (e.g. Haiku, used for cheap dev runs) are called without it.
SERVER_FALLBACK_MODELS: frozenset[str] = frozenset(
    {
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
        "claude-fable-5-1",
        "claude-fable-5-2",
    }
)
SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class ModelPricing:
    """USD per million tokens. Cache writes (5-minute TTL) cost 1.25x input."""

    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * 1.25


# Web search server tool: $10 per 1,000 searches, plus the tokens its results add.
WEB_SEARCH_USD_PER_REQUEST = 10.00 / 1000

# First-party API list prices (checked Dec 2026). Unknown models get no cost estimate.
MODEL_PRICING: dict[str, ModelPricing] = {
    "claude-fable-5-2": ModelPricing(input=8.00, output=40.00, cache_read=0.20),
    "claude-opus-5-5": ModelPricing(input=4.00, output=20.00, cache_read=0.20),
    "claude-opus-5": ModelPricing(input=5.00, output=25.00, cache_read=0.50),
    "claude-sonnet-5-5": ModelPricing(input=2.00, output=10.00, cache_read=0.10),
    "claude-haiku-5-5": ModelPricing(input=0.10, output=0.50, cache_read=0.01),
}


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str | None
    serpapi_key: str | None
    model: str
    max_agent_iterations: int
    max_web_searches: int = DEFAULT_MAX_WEB_SEARCHES


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
        serpapi_key=os.getenv("SERPAPI_KEY"),
        model=os.getenv("TRIPAGENT_MODEL", DEFAULT_MODEL),
        max_agent_iterations=int(
            os.getenv("TRIPAGENT_MAX_ITERATIONS", DEFAULT_MAX_AGENT_ITERATIONS)
        ),
        max_web_searches=int(os.getenv("TRIPAGENT_MAX_WEB_SEARCHES", DEFAULT_MAX_WEB_SEARCHES)),
    )
