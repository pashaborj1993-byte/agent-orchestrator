from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "dev"
    database_url: str = "postgresql+asyncpg://orchestrator:orchestrator@localhost:5432/orchestrator"
    redis_url: str = "redis://localhost:6379/0"
    chroma_url: str = "http://localhost:8000"
    ollama_url: str = "http://localhost:11434"

    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # Readiness checks must be fast so a slow dependency can't pile up probes.
    dependency_timeout_s: float = 2.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
