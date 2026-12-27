"""The request log in Postgres. It stores numbers and results, never prompt or answer text."""

import logging
from importlib.resources import files
from typing import Literal, Protocol
from uuid import UUID

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from thriftgate.schemas import Attempt, ChatRequest

logger = logging.getLogger("thriftgate")

Outcome = Literal["passed", "failed", "unchecked", "error"]


class StoreUnavailable(Exception):
    """The log could not be written. We stop, so no model call goes unrecorded."""

    def __init__(self) -> None:
        super().__init__("Cannot reach Postgres. Start it with: docker compose up -d --wait")


class Store(Protocol):
    async def start_request(self, request_id: UUID, body: ChatRequest) -> None: ...

    async def add_attempt(self, request_id: UUID, number: int, attempt: Attempt) -> None: ...

    async def finish_request(self, request_id: UUID, outcome: Outcome, total_ms: float) -> None: ...

    async def is_up(self) -> bool: ...


class PostgresStore:
    def __init__(self, database_url: str) -> None:
        self._pool = AsyncConnectionPool(
            database_url,
            min_size=1,
            max_size=5,
            timeout=5,
            open=False,
            # Replace connections that died, for example after Postgres restarted.
            check=AsyncConnectionPool.check_connection,
        )

    async def open(self) -> None:
        """Connect and create the tables if they do not exist yet."""
        try:
            await self._pool.open(wait=True, timeout=5)
        except PoolTimeout as exc:
            await self._pool.close()
            raise StoreUnavailable from exc
        schema = files("thriftgate").joinpath("schema.sql").read_bytes()
        async with self._pool.connection() as connection:
            await connection.execute(schema)

    async def close(self) -> None:
        await self._pool.close()

    async def _write(self, query: bytes, values: tuple[object, ...]) -> None:
        try:
            async with self._pool.connection() as connection:
                await connection.execute(query, values)
        except (psycopg.Error, PoolTimeout) as exc:
            logger.error("Could not write to the request log: %s", type(exc).__name__)
            raise StoreUnavailable from exc

    async def start_request(self, request_id: UUID, body: ChatRequest) -> None:
        await self._write(
            b"INSERT INTO requests (id, model, task_type, private) VALUES (%s, %s, %s, %s)",
            (request_id, body.model, body.task.type if body.task else None, body.private),
        )

    async def add_attempt(self, request_id: UUID, number: int, attempt: Attempt) -> None:
        usage, check = attempt.usage, attempt.check
        await self._write(
            b"""
            INSERT INTO attempts (
                request_id, attempt, route, upstream_model, simulated, latency_ms,
                prompt_tokens, completion_tokens, cost_usd,
                check_passed, check_reason, check_ms, error
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                request_id,
                number,
                attempt.route,
                attempt.upstream_model,
                attempt.simulated,
                attempt.latency_ms,
                usage.prompt_tokens if usage else None,
                usage.completion_tokens if usage else None,
                attempt.cost_usd,
                check.passed if check else None,
                check.reason if check else None,
                check.duration_ms if check else None,
                attempt.error,
            ),
        )

    async def finish_request(self, request_id: UUID, outcome: Outcome, total_ms: float) -> None:
        await self._write(
            b"UPDATE requests SET outcome = %s, total_ms = %s WHERE id = %s",
            (outcome, total_ms, request_id),
        )

    async def is_up(self) -> bool:
        try:
            async with self._pool.connection(timeout=2) as connection:
                await connection.execute(b"SELECT 1")
        except (psycopg.Error, PoolTimeout):
            return False
        return True
