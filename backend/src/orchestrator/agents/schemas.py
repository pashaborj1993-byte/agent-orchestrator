from typing import Literal

from pydantic import BaseModel, Field

WorkerName = Literal["researcher", "coder", "writer"]


class Subtask(BaseModel):
    worker: WorkerName
    instruction: str = Field(description="A self-contained instruction for that worker.")


class Plan(BaseModel):
    rationale: str = Field(description="One sentence on why the task is split this way.")
    subtasks: list[Subtask] = Field(min_length=1, max_length=5)


class WorkerStep(BaseModel):
    """One step of a worker: either call a tool, or give the final result.

    Every field is required and the choice is a field of its own. With an optional tool call,
    a small model wrote "I will search the web" and then left it out: Llama 3.2 3B used a tool
    in 0 of 9 tries, and in 6 of 9 with this shape.
    """

    thought: str = Field(description="Brief reasoning for this step.")
    action: Literal["use_tool", "finish"] = Field(
        description="use_tool to call a tool now, finish to give your final result."
    )
    tool: str = Field(description="Name of the tool to call. Empty when finishing.")
    tool_input: str = Field(description="The tool's input. Empty when finishing.")
    content: str = Field(description="Your final result. Empty when calling a tool.")
    confidence: float = Field(ge=0.0, le=1.0, description="How sure you are, 0-1.")


class FinalAnswer(BaseModel):
    answer: str
