"""Operations workspace updates use optimistic concurrency and replace named sections only."""
from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class OperationsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(strict=True, ge=0)
    workspace: str = Field(pattern=r"^[a-f0-9]{64}$")
    change_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    changes: dict[str, Any]
    upserts: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    order: dict[str, list[str]] = Field(default_factory=dict)
    messages: list[str] = Field(default_factory=list, max_length=64)


class PlayerExport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: int = Field(ge=0)
    player_ids: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]] = Field(min_length=1)
    group_ids: list[str] = Field(min_length=1)

    @field_validator("player_ids", "group_ids")
    @classmethod
    def distinct(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("请选择不重复的玩家和群组")
        return values


class TaskCopyTranslation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str = Field(min_length=1, max_length=8000, pattern=r"\S")
    targets: list[Literal["en", "id"]] = Field(min_length=1, max_length=2)

    @field_validator("targets")
    @classmethod
    def unique_targets(cls, targets):
        if len(set(targets)) != len(targets):
            raise ValueError("目标语言不能重复")
        return targets


class LocalContactQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace: str = Field(pattern=r"^[a-f0-9]{64}$")
    query: str = Field(min_length=1, max_length=50, pattern=r"\S")
