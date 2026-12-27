"""The shape of requests and responses. It follows OpenAI's chat completions format."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from thriftgate.checks.types import CheckReport, Task

Route = Literal["local", "hosted"]
# "auto" tries local first. The other two always use that one model.
ModelChoice = Literal["auto", "local", "hosted"]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    # "forbid" rejects options we do not support, instead of quietly ignoring them.
    model_config = ConfigDict(extra="forbid")

    model: ModelChoice
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(default=512, ge=1, le=8192)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: Literal[False] = False
    # Our own additions to the OpenAI format.
    task: Task | None = None  # how to check the answer
    private: bool = False  # True means: never send this to the hosted model


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class Choice(BaseModel):
    index: int = 0
    message: Message
    finish_reason: str | None


class Attempt(BaseModel):
    """One try with one model."""

    route: Route
    upstream_model: str
    simulated: bool
    latency_ms: float
    usage: Usage | None = None
    cost_usd: Decimal | None = None  # None means unknown
    charged_usd: Decimal = Decimal(0)  # what this try took from the budget
    check: CheckReport | None = None  # None means not checked
    error: str | None = None

    @field_serializer("cost_usd", "charged_usd", when_used="json-unless-none")
    def money_as_number(self, amount: Decimal) -> float:
        return float(amount)


class GatewayInfo(BaseModel):
    """Extra facts that ThriftGate adds to the normal response."""

    route: Route  # the model that wrote the returned answer
    escalated: bool
    kept_private: bool  # the check failed, but the private marker stopped the hosted model
    over_budget: bool  # the check failed, but too little budget was left for the hosted model
    check: CheckReport | None  # the result for the returned answer
    total_ms: float
    cost_usd: float | None  # all tries together, or None when any part is unknown
    attempts: list[Attempt]


class ChatResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: ModelChoice
    choices: list[Choice]
    usage: Usage | None
    thriftgate: GatewayInfo
