"""The router: try the cheap model, check the answer, and move up only if the check fails."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from uuid import UUID, uuid4

from thriftgate.backends import Backend, BackendError, Completion
from thriftgate.checks import run_check
from thriftgate.checks.code_check import CodeRunner
from thriftgate.checks.types import CheckUnavailable
from thriftgate.schemas import Attempt, ChatRequest, Route, Usage
from thriftgate.store import ApiKey, Outcome, Store


class PrivateRequestError(Exception):
    """A private request was about to leave this machine."""

    def __init__(self) -> None:
        super().__init__("This request is private, so it cannot go to the hosted model")


class BudgetError(Exception):
    """The key does not have enough budget left."""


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
        # Round up to the 8 decimals that Postgres keeps, so small costs are never lost.
        return (total / 1_000_000).quantize(Decimal("0.00000001"), rounding=ROUND_UP)

    def highest_cost(self, body: ChatRequest) -> Decimal:
        """The most this request should cost. We hold this amount before the call.

        We do not know the provider's tokenizer, so we count one token per byte of text.
        Real text needs far fewer tokens. The extra 16 per message cover its hidden markers.
        """
        prompt_tokens = sum(len(m.content.encode()) + 16 for m in body.messages)
        return self.cost(
            Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=body.max_tokens,
                total_tokens=prompt_tokens + body.max_tokens,
            )
        )


@dataclass(frozen=True)
class RoutedAnswer:
    request_id: UUID
    completion: Completion
    attempts: list[Attempt]
    kept_private: bool  # True when the private marker stopped the hosted model
    over_budget: bool  # True when the budget stopped the hosted model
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
        if hosted_prices is None and not backends["hosted"].simulated:
            raise ValueError("A real hosted model needs prices, or budgets cannot work")
        self._backends = backends
        self._code_runner = code_runner
        self._store = store
        self._hosted_prices = hosted_prices

    async def handle(self, body: ChatRequest, key: ApiKey) -> RoutedAnswer:
        if body.private and body.model == "hosted":
            raise PrivateRequestError
        if key.spent_usd >= key.budget_usd:
            raise BudgetError("The budget for this key is spent")

        request_id = uuid4()
        started = time.perf_counter()
        attempts: list[Attempt] = []
        kept_private = over_budget = False
        # Written before any model call: if the log is down, nothing is spent.
        await self._store.start_request(request_id, key.id, body)

        try:
            if body.model == "hosted":
                held = await self._hold(body, key)
                if held is None:
                    raise BudgetError("Too little budget is left for this request")
                completion = await self._attempt("hosted", body, request_id, attempts, key, held)
            else:
                completion = await self._attempt("local", body, request_id, attempts, key)
                check = attempts[-1].check
                if body.model == "auto" and check is not None and not check.passed:
                    if body.private:
                        kept_private = True
                    elif (held := await self._hold(body, key)) is None:
                        over_budget = True
                    else:
                        completion = await self._attempt(
                            "hosted", body, request_id, attempts, key, held
                        )
        except (BackendError, CheckUnavailable, BudgetError):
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
            kept_private=kept_private,
            over_budget=over_budget,
            total_ms=total_ms,
        )

    async def _hold(self, body: ChatRequest, key: ApiKey) -> Decimal | None:
        """Set aside the highest possible cost. None means that too little budget is left."""
        if self._backends["hosted"].simulated or self._hosted_prices is None:
            return Decimal(0)
        amount = self._hosted_prices.highest_cost(body)
        return amount if await self._store.hold(key.id, amount) else None

    async def _attempt(
        self,
        route: Route,
        body: ChatRequest,
        request_id: UUID,
        attempts: list[Attempt],
        key: ApiKey,
        held: Decimal = Decimal(0),
    ) -> Completion:
        """Ask one model, check its answer, and log the try even when something breaks."""
        if route == "hosted" and body.private:
            # handle() already prevents this. The second guard protects future changes.
            raise PrivateRequestError

        backend = self._backends[route]
        attempt = Attempt(
            route=route,
            upstream_model=backend.model,
            simulated=backend.simulated,
            latency_ms=0,
            # Until we know the real cost, assume the worst. This also covers a crash.
            charged_usd=held,
        )
        started = time.perf_counter()
        try:
            completion = await backend.complete(body.messages, body.max_tokens, body.temperature)
            attempt.latency_ms = _ms_since(started)
            attempt.usage = completion.usage
            attempt.cost_usd = self._cost(route, backend, completion.usage)
            if attempt.cost_usd is not None:
                attempt.charged_usd = attempt.cost_usd
            if body.task:
                attempt.check = await run_check(body.task, completion.text, self._code_runner)
        except BackendError as exc:
            attempt.latency_ms = _ms_since(started)
            attempt.error = str(exc)
            if route == "local" or not exc.maybe_billed:
                attempt.cost_usd = attempt.charged_usd = Decimal(0)
            raise
        except CheckUnavailable as exc:
            attempt.error = str(exc)
            raise
        finally:
            attempts.append(attempt)
            await self._store.add_attempt(request_id, len(attempts), attempt, key.id, held)
        return completion

    def _cost(self, route: Route, backend: Backend, usage: Usage | None) -> Decimal | None:
        """Provider charges only. None means unknown, so it is never mistaken for free."""
        if route == "local":
            return Decimal(0)  # electricity and hardware are not counted
        if backend.simulated or usage is None or self._hosted_prices is None:
            return None
        return self._hosted_prices.cost(usage)
