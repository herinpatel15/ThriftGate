"""Backends: the things that can answer a chat request.

Every backend has the same `complete` method, so the rest of the gateway does not
care whether an answer comes from this machine, a provider, or a fake.
"""

from dataclasses import dataclass
from typing import Protocol

import httpx

from thriftgate.schemas import Message, Usage


@dataclass(frozen=True)
class Completion:
    text: str
    finish_reason: str | None
    usage: Usage | None  # None when the server did not report token counts


class BackendError(Exception):
    """A backend failed. The message is safe to show: no prompt text and no key.

    maybe_billed is False only when we are sure that the provider did no work.
    """

    def __init__(self, message: str, *, status_code: int = 502, maybe_billed: bool = True) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.maybe_billed = maybe_billed


class Backend(Protocol):
    model: str
    simulated: bool

    async def complete(
        self, messages: list[Message], max_tokens: int, temperature: float | None
    ) -> Completion: ...

    async def is_up(self) -> bool: ...


class OpenAICompatibleBackend:
    """Talks to any server with an OpenAI-style /chat/completions endpoint."""

    simulated = False

    def __init__(
        self,
        *,
        name: str,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        api_key: str = "",
        max_tokens_field: str = "max_tokens",
    ) -> None:
        self.name = name
        self.model = model
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._max_tokens_field = max_tokens_field

    async def complete(
        self, messages: list[Message], max_tokens: int, temperature: float | None
    ) -> Completion:
        body: dict[str, object] = {
            "model": self.model,
            "messages": [m.model_dump() for m in messages],
            self._max_tokens_field: max_tokens,
        }
        if temperature is not None:
            body["temperature"] = temperature

        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions", json=body, headers=self._headers
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise BackendError(
                f"Cannot reach the {self.name} model. Is it running?", maybe_billed=False
            ) from exc
        except httpx.TimeoutException as exc:
            raise BackendError(f"The {self.name} model took too long", status_code=504) from exc
        except httpx.RequestError as exc:
            raise BackendError(f"Lost the connection to the {self.name} model") from exc

        # Do not copy the upstream error body: it may repeat private prompt text.
        if response.status_code != 200:
            raise BackendError(
                f"The {self.name} model returned HTTP {response.status_code}",
                maybe_billed=response.status_code >= 500,
            )

        try:
            data = response.json()
            choice = data["choices"][0]
            usage = data.get("usage")
            return Completion(
                text=choice["message"].get("content") or "",
                finish_reason=choice.get("finish_reason"),
                usage=Usage.model_validate(usage) if usage else None,
            )
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise BackendError(f"The {self.name} model sent a reply we cannot read") from exc

    async def is_up(self) -> bool:
        try:
            response = await self._client.get(
                f"{self._base_url}/models", headers=self._headers, timeout=2
            )
        except httpx.RequestError:
            return False
        return response.status_code == 200


class SimulatedBackend:
    """A stand-in for the hosted model. Free, instant, and always the same answer.

    It proves that the wiring works. It says nothing about quality, speed or cost,
    so its results must never go into a report.
    """

    model = "simulated-hosted"
    simulated = True

    async def complete(
        self, messages: list[Message], max_tokens: int, temperature: float | None
    ) -> Completion:
        # No usage: a made-up token count could be mistaken for a measurement.
        return Completion(
            text="[SIMULATED] This is a fake hosted answer. No provider was called.",
            finish_reason="stop",
            usage=None,
        )

    async def is_up(self) -> bool:
        return True
