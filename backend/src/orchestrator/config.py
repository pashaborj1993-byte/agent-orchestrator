from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"
    database_url: str = "postgresql+asyncpg://orchestrator:orchestrator@localhost:5432/orchestrator"
    redis_url: str = "redis://localhost:6379/0"
    chroma_url: str = "http://localhost:8000"
    ollama_url: str = "http://localhost:11434"

    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    # LLM provider chain: "auto", "mock", or a comma list like "openai,anthropic,ollama".
    llm_providers: str = "auto"
    llm_timeout_s: float = 60.0
    openai_model: str = "gpt-5-mini"
    anthropic_model: str = "claude-sonnet-5-5"
    ollama_model: str = "llama3.2:3b"
    mock_latency_s: float = 0.0

    # Memory embeddings: "auto" (OpenAI if key, else offline hashing), "openai", "ollama", "hash".
    embeddings: str = "auto"
    ollama_embed_model: str = "nomic-embed-text"

    # Queue and human review
    max_queue_depth: int = 1000
    task_soft_timeout_s: int = 300
    # A running task whose worker is silent this long is given to another worker.
    task_lease_s: float = 60.0
    sweep_interval_s: float = 30.0
    max_recoveries: int = 3
    escalation_threshold: float = 0.6

    # Tools
    enable_code_exec: bool = True
    enable_web_search: bool = True

    # Readiness checks must be fast so a slow dependency can't pile up probes.
    dependency_timeout_s: float = 2.0


def has_secret(value: SecretStr | None) -> bool:
    return value is not None and bool(value.get_secret_value().strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
