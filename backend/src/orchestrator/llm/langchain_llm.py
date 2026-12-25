from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from orchestrator.llm.base import T, TokenUsage, report_usage


class LangChainLLM:
    """Adapts any LangChain chat model (OpenAI, Anthropic, Ollama) to our LLM protocol."""

    def __init__(self, name: str, model: BaseChatModel, model_id: str) -> None:
        self.name = name
        self._model = model
        self._model_id = model_id

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        # json_schema, not the tool-calling method: newer Claude models reject forced tool calls.
        runnable = self._model.with_structured_output(
            schema, method="json_schema", include_raw=True
        )
        out = await runnable.ainvoke([SystemMessage(system), HumanMessage(user)])
        assert isinstance(out, dict)  # because of include_raw
        if tokens := getattr(out["raw"], "usage_metadata", None):
            report_usage(
                TokenUsage(self._model_id, tokens["input_tokens"], tokens["output_tokens"])
            )
        if out["parsing_error"] is not None:
            raise out["parsing_error"]
        if out["parsed"] is None:  # e.g. the model refused
            raise ValueError(f"{self.name} returned no usable answer")
        return schema.model_validate(out["parsed"])
