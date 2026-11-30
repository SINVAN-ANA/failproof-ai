"""Public OpenAI-compatible request and response schemas."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = None
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)
    stop: str | list[str] | None = None
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    n: Literal[1] = 1
    stream: bool = False

    @model_validator(mode="after")
    def validate_token_limit(self) -> "ChatCompletionRequest":
        if self.max_tokens is not None and self.max_completion_tokens is not None:
            raise ValueError("Use only one of max_tokens and max_completion_tokens")
        return self

    def to_upstream_payload(self, model_name: str) -> dict[str, Any]:
        result = self.model_dump(exclude_none=True)
        result["model"] = model_name
        if "max_completion_tokens" in result:
            result["max_tokens"] = result.pop("max_completion_tokens")
        return result


class ErrorDetails(BaseModel):
    message: str
    type: str
    code: str
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetails
