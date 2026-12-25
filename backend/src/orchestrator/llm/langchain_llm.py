import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from orchestrator.llm.base import T, TokenUsage, report_usage


def _first_object(text: str) -> object | None:
    """Some models write several JSON objects in one reply: a tool call, and then the steps they
    imagine after it. Only the first one is an answer to what we asked."""
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]  # type: ignore[no-any-return]
    except ValueError:
        return None


class LangChainLLM:
    """Adapts any LangChain chat model (OpenAI, Anthropic, Ollama) to our LLM protocol."""

    def __init__(self, name: str, model: BaseChatModel, model_id: str) -> None:
        self.name = name
        self._model = model
        self._model_id = model_id

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        # json_schema, not the tool-calling method: newer Claude models reject forced tool calls.
        # OpenAI gets the schema as plain JSON: given a class, its library parses the reply itself,
        # and when that fails the reply is lost, together with the number of tokens we paid for.
        runnable = (
            self._model.with_structured_output(
                schema.model_json_schema(), method="json_schema", include_raw=True, strict=True
            )
            if self.name == "openai"
            else self._model.with_structured_output(schema, method="json_schema", include_raw=True)
        )
        out = await runnable.ainvoke([SystemMessage(system), HumanMessage(user)])
        assert isinstance(out, dict)  # because of include_raw
        raw = out["raw"]
        if tokens := getattr(raw, "usage_metadata", None):
            report_usage(
                TokenUsage(self._model_id, tokens["input_tokens"], tokens["output_tokens"])
            )
        first = _first_object(raw.text)
        if first is None:  # e.g. the model refused, or was cut off
            raise ValueError(f"{self.name} returned no usable answer")
        return schema.model_validate(first)
