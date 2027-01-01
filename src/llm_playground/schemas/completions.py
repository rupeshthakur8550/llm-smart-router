from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(..., min_length=1)


class ChatResponseMessage(BaseModel):
    role: Literal["system", "user", "assistant"] = "assistant"
    content: str = ""


class ChatCompletionRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=256)
    messages: list[ChatMessage] = Field(..., min_length=1)
    connection_id: UUID | None = None
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=128000)
    stream: bool = False
    user: str | None = Field(default=None, max_length=128)
    prompt_policy: Literal["raw", "concise", "role_concise"] | None = None
    intelligence_policy: Literal["off", "standard", "compress"] | None = None
    prompt_profile: str | None = Field(default=None, max_length=64)
    routing_profile: Literal[
        "auto", "fast", "economy", "quality", "reasoning", "private", "raw"
    ] = "auto"
    cache_control: Literal["auto", "no-store"] = "auto"


class ChatCompletionChoice(BaseModel):
    index: int = 0
    message: ChatResponseMessage | ChatMessage
    finish_reason: str = "stop"


class UsageStats(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    model: str
    choices: list[ChatCompletionChoice]
    usage: UsageStats


class EmbeddingRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=256)
    input: str | list[str]
    connection_id: UUID | None = None
    user: str | None = Field(default=None, max_length=128)


class EmbeddingDataItem(BaseModel):
    object: str = "embedding"
    index: int
    embedding: list[float]


class EmbeddingResponse(BaseModel):
    object: str = "embedding.list"
    model: str
    data: list[EmbeddingDataItem]
    usage: UsageStats
