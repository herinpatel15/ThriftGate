"""The gateway: one API in front of the local and the hosted model."""

import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from thriftgate.backends import (
    Backend,
    BackendError,
    OpenAICompatibleBackend,
    SimulatedBackend,
)
from thriftgate.checks import run_check
from thriftgate.checks.code_check import CodeRunner, DockerCodeRunner
from thriftgate.checks.types import CheckUnavailable
from thriftgate.config import Settings
from thriftgate.schemas import (
    ChatRequest,
    ChatResponse,
    Choice,
    GatewayInfo,
    Message,
    Route,
)


def build_backends(settings: Settings, client: httpx.AsyncClient) -> dict[Route, Backend]:
    local = OpenAICompatibleBackend(
        name="local",
        client=client,
        base_url=settings.local_base_url,
        model=settings.local_model,
    )
    hosted: Backend = SimulatedBackend()
    if settings.hosted_mode == "real":
        hosted = OpenAICompatibleBackend(
            name="hosted",
            client=client,
            base_url=settings.hosted_base_url,
            model=settings.hosted_model,
            api_key=settings.hosted_api_key.get_secret_value(),
            max_tokens_field=settings.hosted_max_tokens_field,
        )
    return {"local": local, "hosted": hosted}


def create_app(
    settings: Settings | None = None,
    backends: Mapping[Route, Backend] | None = None,
    code_runner: CodeRunner | None = None,
) -> FastAPI:
    """Build the app. Tests pass fake backends, so they need no model and no network."""
    settings = settings or Settings()
    runner = code_runner or DockerCodeRunner(
        image=settings.code_check_image, timeout_seconds=settings.code_check_timeout_seconds
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
            app.state.backends = backends or build_backends(settings, client)
            yield

    app = FastAPI(title="ThriftGate", version="0.2.0", lifespan=lifespan)

    @app.exception_handler(BackendError)
    async def backend_error(_: Request, exc: BackendError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"message": str(exc), "type": "backend_error"}},
        )

    @app.exception_handler(CheckUnavailable)
    async def check_unavailable(_: Request, exc: CheckUnavailable) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"error": {"message": str(exc), "type": "check_unavailable"}},
        )

    @app.get("/healthz")
    async def healthz(request: Request) -> dict[str, object]:
        local: Backend = request.app.state.backends["local"]
        hosted: Backend = request.app.state.backends["hosted"]
        return {
            "gateway": "up",
            "local": "up" if await local.is_up() else "down",
            # Not contacted here, so that a health check never uses your key.
            "hosted": "simulated" if hosted.simulated else "configured",
        }

    @app.get("/v1/models")
    async def models() -> dict[str, object]:
        return {
            "object": "list",
            "data": [
                {"id": route, "object": "model", "created": 0, "owned_by": "thriftgate"}
                for route in ("local", "hosted")
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request) -> ChatResponse:
        backend: Backend = request.app.state.backends[body.model]

        started = time.perf_counter()
        result = await backend.complete(body.messages, body.max_tokens, body.temperature)
        latency_ms = (time.perf_counter() - started) * 1000

        check = await run_check(body.task, result.text, runner) if body.task else None

        return ChatResponse(
            id=f"chatcmpl-{uuid.uuid4().hex}",
            created=int(time.time()),
            model=body.model,
            choices=[
                Choice(
                    message=Message(role="assistant", content=result.text),
                    finish_reason=result.finish_reason,
                )
            ],
            usage=result.usage,
            thriftgate=GatewayInfo(
                route=body.model,
                upstream_model=backend.model,
                latency_ms=round(latency_ms, 1),
                simulated=backend.simulated,
                check=check,
            ),
        )

    return app
