"""The shape of requests and responses. It follows OpenAI's chat completions format."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from thriftgate.checks.types import CheckReport, Task

Route = Literal["local", "hosted"]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    # "forbid" rejects options we do not support, instead of quietly ignoring them.
    model_config = ConfigDict(extra="forbid")

    model: Route
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=8192)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: Literal[False] = False
    # Our own addition to the OpenAI format: how to check the answer.
    task: Task | None = None


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class Choice(BaseModel):
    index: int = 0
    message: Message
    finish_reason: str | None


class GatewayInfo(BaseModel):
    """Extra facts that ThriftGate adds to the normal response."""

    route: Route
    upstream_model: str
    latency_ms: float
    simulated: bool
    check: CheckReport | None  # None when the request had no task


class ChatResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: Route
    choices: list[Choice]
    usage: Usage | None
    thriftgate: GatewayInfo
