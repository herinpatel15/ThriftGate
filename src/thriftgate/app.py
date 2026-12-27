"""The gateway: one API in front of the local and the hosted model."""

import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from thriftgate import __version__
from thriftgate.backends import (
    Backend,
    BackendError,
    OpenAICompatibleBackend,
    SimulatedBackend,
)
from thriftgate.checks.code_check import CodeRunner, DockerCodeRunner
from thriftgate.checks.types import CheckUnavailable
from thriftgate.config import Settings
from thriftgate.router import BudgetError, Prices, PrivateRequestError, RoutedAnswer, Router
from thriftgate.schemas import (
    ChatRequest,
    ChatResponse,
    Choice,
    GatewayInfo,
    Message,
    Route,
)
from thriftgate.store import ApiKey, PostgresStore, Store, StoreUnavailable


class InvalidKeyError(Exception):
    def __init__(self) -> None:
        super().__init__("Send a valid ThriftGate key: Authorization: Bearer tg-...")


bearer = HTTPBearer(auto_error=False, description="A ThriftGate key that starts with tg-")


async def require_key(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> ApiKey:
    key = None
    if credentials:
        key = await request.app.state.store.find_key(credentials.credentials)
    if key is None:
        raise InvalidKeyError
    return key


def build_backends(
    settings: Settings, local_client: httpx.AsyncClient, hosted_client: httpx.AsyncClient
) -> dict[Route, Backend]:
    local = OpenAICompatibleBackend(
        name="local",
        client=local_client,
        base_url=settings.local_base_url,
        model=settings.local_model,
    )
    hosted: Backend = SimulatedBackend()
    if settings.hosted_mode == "real":
        hosted = OpenAICompatibleBackend(
            name="hosted",
            client=hosted_client,
            base_url=settings.hosted_base_url,
            model=settings.hosted_model,
            api_key=settings.hosted_api_key.get_secret_value(),
            max_tokens_field=settings.hosted_max_tokens_field,
        )
    return {"local": local, "hosted": hosted}


def build_prices(settings: Settings) -> Prices | None:
    if settings.hosted_input_usd_per_mtok is None or settings.hosted_output_usd_per_mtok is None:
        return None
    return Prices(settings.hosted_input_usd_per_mtok, settings.hosted_output_usd_per_mtok)


def build_response(body: ChatRequest, answer: RoutedAnswer) -> ChatResponse:
    final = answer.attempts[-1]
    costs = [attempt.cost_usd for attempt in answer.attempts]
    return ChatResponse(
        id=f"chatcmpl-{answer.request_id}",
        created=int(time.time()),
        model=body.model,
        choices=[
            Choice(
                message=Message(role="assistant", content=answer.completion.text),
                finish_reason=answer.completion.finish_reason,
            )
        ],
        usage=answer.completion.usage,
        thriftgate=GatewayInfo(
            route=final.route,
            escalated=len(answer.attempts) > 1,
            kept_private=answer.kept_private,
            over_budget=answer.over_budget,
            check=final.check,
            total_ms=answer.total_ms,
            cost_usd=None if None in costs else float(sum(costs)),
            attempts=answer.attempts,
        ),
    )


def create_app(
    settings: Settings | None = None,
    backends: Mapping[Route, Backend] | None = None,
    code_runner: CodeRunner | None = None,
    store: Store | None = None,
) -> FastAPI:
    """Build the app. Tests pass fakes, so they need no model, network or database."""
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        timeout = settings.request_timeout_seconds
        postgres = None if store else PostgresStore(settings.database_url.get_secret_value())
        if postgres:
            await postgres.open()
            await postgres.charge_leftover_holds()
        try:
            async with (
                # trust_env=False: a proxy setting must not carry local requests elsewhere.
                httpx.AsyncClient(timeout=timeout, trust_env=False) as local_client,
                httpx.AsyncClient(timeout=timeout) as hosted_client,
            ):
                app.state.store = store or postgres
                app.state.backends = backends or build_backends(
                    settings, local_client, hosted_client
                )
                app.state.router = Router(
                    backends=app.state.backends,
                    code_runner=code_runner
                    or DockerCodeRunner(
                        image=settings.code_check_image,
                        timeout_seconds=settings.code_check_timeout_seconds,
                    ),
                    store=app.state.store,
                    hosted_prices=build_prices(settings),
                )
                yield
        finally:
            if postgres:
                await postgres.close()

    app = FastAPI(title="ThriftGate", version=__version__, lifespan=lifespan)

    def error_response(status_code: int, error_type: str, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status_code, content={"error": {"message": str(exc), "type": error_type}}
        )

    @app.exception_handler(BackendError)
    async def backend_error(_: Request, exc: BackendError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": str(exc),
                    "type": "backend_error",
                    "maybe_billed": exc.maybe_billed,
                }
            },
        )

    @app.exception_handler(CheckUnavailable)
    async def check_unavailable(_: Request, exc: CheckUnavailable) -> JSONResponse:
        return error_response(503, "check_unavailable", exc)

    @app.exception_handler(StoreUnavailable)
    async def store_unavailable(_: Request, exc: StoreUnavailable) -> JSONResponse:
        return error_response(503, "log_unavailable", exc)

    @app.exception_handler(PrivateRequestError)
    async def private_request(_: Request, exc: PrivateRequestError) -> JSONResponse:
        return error_response(403, "private_request", exc)

    @app.exception_handler(BudgetError)
    async def over_budget(_: Request, exc: BudgetError) -> JSONResponse:
        return error_response(402, "over_budget", exc)

    @app.exception_handler(InvalidKeyError)
    async def invalid_key(_: Request, exc: InvalidKeyError) -> JSONResponse:
        response = error_response(401, "invalid_key", exc)
        response.headers["WWW-Authenticate"] = "Bearer"
        return response

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, object]:
        local: Backend = request.app.state.backends["local"]
        hosted: Backend = request.app.state.backends["hosted"]
        return {
            "gateway": "up",
            "database": "up" if await request.app.state.store.is_up() else "down",
            "local": "up" if await local.is_up() else "down",
            # Not contacted here, so that a health check never uses your key.
            "hosted": "simulated" if hosted.simulated else "configured",
        }

    @app.get("/v1/models")
    async def models() -> dict[str, object]:
        return {
            "object": "list",
            "data": [
                {"id": name, "object": "model", "created": 0, "owned_by": "thriftgate"}
                for name in ("auto", "local", "hosted")
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat(
        body: ChatRequest, request: Request, key: Annotated[ApiKey, Depends(require_key)]
    ) -> ChatResponse:
        router: Router = request.app.state.router
        return build_response(body, await router.handle(body, key))

    return app
