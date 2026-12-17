"""Contracts shared by the planner, CLI and local interface."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Short = Annotated[str, Field(min_length=1, max_length=240)]
Long = Annotated[str, Field(min_length=1, max_length=800)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Record):
    url: Short
    title: Short
    text: Annotated[str, Field(min_length=120, max_length=16000)]


class Technique(Record):
    method: Short
    tool: Short
    reason: Long


class Concept(Record):
    title: Short
    audience: Short
    goal: Short
    opening: Long
    materials: Annotated[list[Short], Field(max_length=5)]
    techniques: Annotated[list[Technique], Field(min_length=1, max_length=5)]


class Brief(Record):
    questions: Annotated[list[Short], Field(max_length=2)]
    assumptions: Annotated[list[Short], Field(max_length=4)]
    concepts: Annotated[list[Concept], Field(min_length=2, max_length=3)]
    recommended: Annotated[int, Field(ge=0, le=2)]
    rationale: Long

    @model_validator(mode="after")
    def check_recommendation(self) -> "Brief":
        if self.recommended >= len(self.concepts):
            raise ValueError("Invalid recommendation number")
        if len({c.title.casefold() for c in self.concepts}) != len(self.concepts):
            raise ValueError("Repeated concepts")
        return self


class Block(Record):
    kind: Literal["intro", "body", "outro"]
    title: Short
    description: Long
    say: Long
    show: Long
    caption: Short
    techniques: Annotated[list[Short], Field(min_length=1, max_length=5)]


class Plan(Record):
    blocks: Annotated[list[Block], Field(min_length=3, max_length=6)]

    @model_validator(mode="after")
    def check_structure(self) -> "Plan":
        kinds = [b.kind for b in self.blocks]
        if kinds != ["intro", *["body"] * (len(kinds) - 2), "outro"]:
            raise ValueError("Expected intro, body, outro")
        return self


class Start(Record):
    url: Short


class Refine(Record):
    source: Source
    answers: Annotated[str, Field(min_length=1, max_length=1600)]


class Choice(Record):
    source: Source
    brief: Brief
    selected: Annotated[list[int], Field(max_length=2)] = Field(default_factory=list)
    direction: Annotated[str, Field(max_length=1000)] = ""

    @model_validator(mode="after")
    def check_indexes(self) -> "Choice":
        if len(set(self.selected)) != len(self.selected) or any(
            i < 0 or i >= len(self.brief.concepts) for i in self.selected
        ):
            raise ValueError("Invalid selection")
        return self


class Revision(Record):
    choice: Choice
    plan: Plan
    index: int
    feedback: Long

    @model_validator(mode="after")
    def check_index(self) -> "Revision":
        if not 0 <= self.index < len(self.plan.blocks):
            raise ValueError("Block does not exist")
        return self
