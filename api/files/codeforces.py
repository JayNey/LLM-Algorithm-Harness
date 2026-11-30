"""Bounded Codeforces requests; network targets never come from user input."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_CODEFORCES_BATCH = 50
CodeforcesKey = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,8}_[A-Z][A-Z0-9]{0,9}$")]
CodeforcesTag = Annotated[str, Field(pattern=r"^[a-z0-9*][a-z0-9 *-]{0,79}$")]


class CodeforcesPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contest: int | None = Field(default=None, strict=True, ge=1, le=999999999)
    min_rating: int | None = Field(default=None, strict=True, ge=0, le=10000)
    max_rating: int | None = Field(default=None, strict=True, ge=0, le=10000)
    tags: list[CodeforcesTag] = Field(default_factory=list, max_length=10)
    limit: int = Field(default=20, strict=True, ge=1, le=MAX_CODEFORCES_BATCH)

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: object) -> object:
        if isinstance(value, list):
            return [item.strip().lower() if isinstance(item, str) else item for item in value]
        return value

    @model_validator(mode="after")
    def rating_range(self) -> CodeforcesPreviewRequest:
        if (
            self.min_rating is not None
            and self.max_rating is not None
            and self.min_rating > self.max_rating
        ):
            raise ValueError("min_rating cannot exceed max_rating")
        return self


class CodeforcesCandidate(BaseModel):
    key: CodeforcesKey
    title: str = Field(min_length=1)
    rating: int | None = Field(default=None, ge=0)
    tags: list[str]
    source_url: str


class CodeforcesBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: list[CodeforcesKey] = Field(min_length=1, max_length=MAX_CODEFORCES_BATCH)
