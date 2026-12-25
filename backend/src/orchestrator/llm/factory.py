from pydantic import SecretStr

from orchestrator.config import Settings, has_secret
from orchestrator.llm.base import LLM
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM


def build_llm(settings: Settings) -> FallbackLLM:
    """Build the provider chain from LLM_PROVIDERS.

    "auto" means: OpenAI if a key is set, then Anthropic if a key is set, then local Ollama.
    "mock" uses the offline model (no network), e.g. for load tests.
    """
    names = [n.strip() for n in settings.llm_providers.split(",") if n.strip()]
    if names == ["auto"]:
        names = [
            *(["openai"] if has_secret(settings.openai_api_key) else []),
            *(["anthropic"] if has_secret(settings.anthropic_api_key) else []),
            "ollama",
        ]
    for name, model in (("openai", settings.openai_model), ("anthropic", settings.anthropic_model)):
        if name in names and model not in settings.model_prices:
            raise ValueError(
                f"no price known for {model!r}, so its cost can't be limited: "
                "add it to MODEL_PRICES"
            )
    providers: list[LLM] = [_provider(n, settings) for n in names]
    return FallbackLLM(providers, timeout_s=settings.llm_timeout_s)


def _provider(name: str, s: Settings) -> LLM:
    # Imports are local so the mock path never loads provider SDKs.
    from orchestrator.llm.langchain_llm import LangChainLLM

    if name == "openai":
        from langchain_openai import ChatOpenAI

        return LangChainLLM(
            "openai",
            ChatOpenAI(
                model=s.openai_model,
                api_key=s.openai_api_key,
                base_url=s.openai_compatible_url or None,
                max_retries=1,
                max_tokens=s.llm_max_output_tokens,  # type: ignore[call-arg]
            ),
            s.openai_model,
        )
    if name == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return LangChainLLM(
            "anthropic",
            ChatAnthropic(  # type: ignore[call-arg]
                model_name=s.anthropic_model,
                api_key=s.anthropic_api_key or SecretStr(""),
                max_retries=1,
                max_tokens=s.llm_max_output_tokens,
            ),
            s.anthropic_model,
        )
    if name == "ollama":
        from langchain_ollama import ChatOllama

        ollama = ChatOllama(
            model=s.ollama_model, base_url=s.ollama_url, num_predict=s.llm_max_output_tokens
        )
        return LangChainLLM("ollama", ollama, f"ollama/{s.ollama_model}")
    if name == "mock":
        return MockLLM(latency_s=s.mock_latency_s)
    raise ValueError(f"unknown LLM provider: {name!r}")
