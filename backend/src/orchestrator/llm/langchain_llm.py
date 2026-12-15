from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from orchestrator.llm.base import T


class LangChainLLM:
    """Adapts any LangChain chat model (OpenAI, Anthropic, Ollama) to our LLM protocol."""

    def __init__(self, name: str, model: BaseChatModel) -> None:
        self.name = name
        self._model = model

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        runnable = self._model.with_structured_output(schema)
        result = await runnable.ainvoke([SystemMessage(system), HumanMessage(user)])
        if isinstance(result, schema):
            return result
        return schema.model_validate(result)
