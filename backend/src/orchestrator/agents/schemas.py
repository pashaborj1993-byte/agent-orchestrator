from typing import Literal

from pydantic import BaseModel, Field

WorkerName = Literal["researcher", "coder", "writer"]


class Subtask(BaseModel):
    worker: WorkerName
    instruction: str = Field(description="A self-contained instruction for that worker.")


class Plan(BaseModel):
    rationale: str = Field(description="One sentence on why the task is split this way.")
    subtasks: list[Subtask] = Field(min_length=1, max_length=5)


class WorkerOutput(BaseModel):
    content: str
    confidence: float = Field(ge=0.0, le=1.0, description="How sure you are, 0 to 1.")


class FinalAnswer(BaseModel):
    answer: str
