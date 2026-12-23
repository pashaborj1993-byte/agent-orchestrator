from typing import Any, Literal

from pydantic import BaseModel, Field

WorkerName = Literal["researcher", "coder", "writer"]


def _no_default(schema: dict[str, Any]) -> None:
    """OpenAI's strict schemas don't take a non-null `default`; we still want one in Python."""
    schema.pop("default", None)


class Subtask(BaseModel):
    worker: WorkerName
    instruction: str = Field(description="A self-contained instruction for that worker.")


class Plan(BaseModel):
    rationale: str = Field(description="One sentence on why the task is split this way.")
    subtasks: list[Subtask] = Field(min_length=1, max_length=5)


class ToolCall(BaseModel):
    tool: str = Field(description="Name of one of the tools you were given.")
    input: str = Field(description="The tool's input.")


class WorkerStep(BaseModel):
    """One step of a worker: either call a tool, or give the final result."""

    thought: str = Field(description="Brief reasoning for this step.")
    tool_call: ToolCall | None = Field(
        default=None, description="Set to call a tool. Leave empty to finish."
    )
    content: str = Field(
        default="",
        description="Your final result. Empty when calling a tool.",
        json_schema_extra=_no_default,
    )
    confidence: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="How sure you are, 0-1.",
        json_schema_extra=_no_default,
    )


class FinalAnswer(BaseModel):
    answer: str
