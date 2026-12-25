import pytest

from orchestrator.config import Settings
from orchestrator.llm.factory import build_llm


def names(s: Settings) -> list[str]:
    return [p.name for p in build_llm(s).providers]


def test_auto_without_keys_uses_local_model() -> None:
    assert names(Settings(openai_api_key=None, anthropic_api_key=None)) == ["ollama"]


def test_auto_with_keys_orders_openai_anthropic_ollama() -> None:
    s = Settings(openai_api_key="sk-test", anthropic_api_key="sk-ant-test")
    assert names(s) == ["openai", "anthropic", "ollama"]


def test_explicit_mock() -> None:
    assert names(Settings(llm_providers="mock")) == ["mock"]


def test_blank_keys_count_as_missing() -> None:
    # docker-compose passes OPENAI_API_KEY="" when the variable is unset.
    assert names(Settings(openai_api_key="", anthropic_api_key="  ")) == ["ollama"]


def test_paid_model_without_a_price_is_refused() -> None:
    s = Settings(llm_providers="openai", openai_api_key="sk-test", openai_model="gpt-unknown")
    with pytest.raises(ValueError, match="no price known"):
        build_llm(s)
