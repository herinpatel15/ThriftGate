"""The router: try the cheap model, check the answer, and move up only if the check fails."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid4

from thriftgate.backends import Backend, BackendError, Completion
from thriftgate.checks import run_check
from thriftgate.checks.code_check import CodeRunner
from thriftgate.checks.types import CheckUnavailable
from thriftgate.schemas import Attempt, ChatRequest, Route, Usage
from thriftgate.store import Outcome, Store


class PrivateRequestError(Exception):
    """A private request was about to leave this machine."""

    def __init__(self) -> None:
        super().__init__("This request is private, so it cannot go to the hosted model")


@dataclass(frozen=True)
class Prices:
    """What a provider charges, in US dollars per million tokens."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal

    def cost(self, usage: Usage) -> Decimal:
        total = (
            usage.prompt_tokens * self.input_per_mtok
            + usage.completion_tokens * self.output_per_mtok
        )
        return total / 1_000_000


@dataclass(frozen=True)
class RoutedAnswer:
    request_id: UUID
    completion: Completion
    attempts: list[Attempt]
    kept_private: bool  # True when only the private marker stopped the hosted model
    total_ms: float


def _ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


class Router:
    def __init__(
        self,
        *,
        backends: Mapping[Route, Backend],
        code_runner: CodeRunner,
        store: Store,
        hosted_prices: Prices | None,
    ) -> None:
        self._backends = backends
        self._code_runner = code_runner
        self._store = store
        self._hosted_prices = hosted_prices

    async def handle(self, body: ChatRequest) -> RoutedAnswer:
        if body.private and body.model == "hosted":
            raise PrivateRequestError

        request_id = uuid4()
        started = time.perf_counter()
        attempts: list[Attempt] = []
        # Written before any model call: if the log is down, nothing is spent.
        await self._store.start_request(request_id, body)

        try:
            first: Route = "hosted" if body.model == "hosted" else "local"
            completion = await self._attempt(first, body, request_id, attempts)
            check_failed = attempts[-1].check is not None and not attempts[-1].check.passed
            can_escalate = body.model == "auto" and check_failed
            if can_escalate and not body.private:
                completion = await self._attempt("hosted", body, request_id, attempts)
        except (BackendError, CheckUnavailable):
            await self._store.finish_request(request_id, "error", _ms_since(started))
            raise

        check = attempts[-1].check
        outcome: Outcome = "unchecked"
        if check is not None:
            outcome = "passed" if check.passed else "failed"
        total_ms = _ms_since(started)
        await self._store.finish_request(request_id, outcome, total_ms)
        return RoutedAnswer(
            request_id=request_id,
            completion=completion,
            attempts=attempts,
            kept_private=can_escalate and body.private,
            total_ms=total_ms,
        )

    async def _attempt(
        self, route: Route, body: ChatRequest, request_id: UUID, attempts: list[Attempt]
    ) -> Completion:
        """Ask one model, check its answer, and log the try even when something breaks."""
        if route == "hosted" and body.private:
            # handle() already prevents this. The second guard protects future changes.
            raise PrivateRequestError

        backend = self._backends[route]
        attempt = Attempt(
            route=route, upstream_model=backend.model, simulated=backend.simulated, latency_ms=0
        )
        started = time.perf_counter()
        try:
            completion = await backend.complete(body.messages, body.max_tokens, body.temperature)
            attempt.latency_ms = _ms_since(started)
            attempt.usage = completion.usage
            attempt.cost_usd = self._cost(route, backend, completion.usage)
            if body.task:
                attempt.check = await run_check(body.task, completion.text, self._code_runner)
        except BackendError as exc:
            attempt.latency_ms = _ms_since(started)
            attempt.cost_usd = self._cost(route, backend, None)
            attempt.error = str(exc)
            raise
        except CheckUnavailable as exc:
            attempt.error = str(exc)
            raise
        finally:
            attempts.append(attempt)
            await self._store.add_attempt(request_id, len(attempts), attempt)
        return completion

    def _cost(self, route: Route, backend: Backend, usage: Usage | None) -> Decimal | None:
        """Provider charges only. None means unknown, so it is never mistaken for free."""
        if route == "local":
            return Decimal(0)  # electricity and hardware are not counted
        if backend.simulated or usage is None or self._hosted_prices is None:
            return None
        return self._hosted_prices.cost(usage)
