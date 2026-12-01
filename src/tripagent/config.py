"""Settings loaded from environment variables (and a local .env file)."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_AGENT_ITERATIONS = 15


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str | None
    serpapi_key: str | None
    model: str
    max_agent_iterations: int


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
        serpapi_key=os.getenv("SERPAPI_KEY"),
        model=os.getenv("TRIPAGENT_MODEL", DEFAULT_MODEL),
        max_agent_iterations=int(
            os.getenv("TRIPAGENT_MAX_ITERATIONS", DEFAULT_MAX_AGENT_ITERATIONS)
        ),
    )
