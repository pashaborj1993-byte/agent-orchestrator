from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+asyncpg://orchestrator:orchestrator@localhost:5432/orchestrator"
    redis_url: str = "redis://localhost:6379/0"
    chroma_url: str = "http://localhost:8000"
    ollama_url: str = "http://localhost:11434"

    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    # LLM provider chain: "auto", "mock", or a comma list like "openai,anthropic,ollama".
    llm_providers: str = "auto"
    llm_timeout_s: float = 60.0
    # Caps the cost of a single call. Includes the model's hidden reasoning, so don't go too low.
    llm_max_output_tokens: int = 8000
    openai_model: str = "gpt-6.1-terra"
    # Another service with the same API, such as OpenRouter. The key and model are then its own.
    openai_compatible_url: str = ""
    anthropic_model: str = "claude-sonnet-5-5"
    ollama_model: str = "llama3.2:3b"
    mock_latency_s: float = 0.0
    # USD per million tokens as [input, output]. A paid model without a price is refused at
    # startup, because its cost could not be limited. Checked against the providers' price
    # pages in December 2026; override with MODEL_PRICES='{"model": [in, out]}'.
    model_prices: dict[str, tuple[float, float]] = {
        "gpt-6.1-terra": (1.00, 5.00),
        "gpt-6-luna": (0.10, 0.50),
        "claude-sonnet-5-5": (2.00, 10.00),
        "claude-haiku-5-5": (0.10, 0.50),
    }

    # Memory embeddings: "auto" (OpenAI if key, else offline hashing), "openai", "ollama", "hash".
    embeddings: str = "auto"
    ollama_embed_model: str = "nomic-embed-text"

    # Queue and human review
    max_queue_depth: int = 1000
    task_timeout_s: int = 300
    # A running task whose worker is silent this long is given to another worker.
    task_lease_s: float = 60.0
    sweep_interval_s: float = 30.0
    max_recoveries: int = 3
    escalation_threshold: float = 0.6

    # Tools
    # "sandbox" runs code in the separate sandbox container and refuses if it is unreachable.
    # "unsafe-local" runs it on the worker itself: only for development on your own machine.
    code_exec: Literal["sandbox", "unsafe-local", "off"] = "sandbox"
    sandbox_socket: str = "/run/sandbox/sandbox.sock"
    enable_web_search: bool = True

    # Accounts
    signup_enabled: bool = True
    signup_code: SecretStr | None = None  # when set, signing up needs this code
    session_days: int = 14
    cookie_secure: bool = False  # set to true behind HTTPS

    # Limits per user, and for everyone together (0 budget = no spending at all)
    user_monthly_budget_usd: float = 5.0
    total_monthly_budget_usd: float = 50.0
    user_max_active_tasks: int = 3
    user_max_streams: int = 20  # open live-update connections, per API process
    enable_inline_run: bool = False  # POST /tasks/run, for debugging

    log_json: bool = False
    worker_metrics_port: int = 9100

    # Readiness checks must be fast so a slow dependency can't pile up probes.
    dependency_timeout_s: float = 2.0


def has_secret(value: SecretStr | None) -> bool:
    return value is not None and bool(value.get_secret_value().strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
