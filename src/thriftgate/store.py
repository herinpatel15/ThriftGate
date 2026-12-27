"""The request log and the budgets in Postgres. Prompt and answer text are never stored."""

import hashlib
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from importlib.resources import files
from typing import Literal, Protocol
from uuid import UUID

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from thriftgate.schemas import Attempt, ChatRequest

logger = logging.getLogger("thriftgate")

Outcome = Literal["passed", "failed", "unchecked", "error"]


_KEY_COLUMNS = "id, name, budget_usd, spent_usd, held_usd, disabled"


class StoreUnavailable(Exception):
    """The log could not be written. We stop, so no model call goes unrecorded."""

    def __init__(self) -> None:
        super().__init__("Cannot reach Postgres. Start it with: docker compose up -d --wait")


@dataclass(frozen=True)
class ApiKey:
    id: UUID
    name: str
    budget_usd: Decimal
    spent_usd: Decimal
    held_usd: Decimal
    disabled: bool


def hash_key(raw_key: str) -> bytes:
    # A plain hash is enough here, because our keys are long and random. Passwords that
    # people choose would need a slow hash instead.
    return hashlib.sha256(raw_key.encode()).digest()


class Store(Protocol):
    async def find_key(self, raw_key: str) -> ApiKey | None: ...

    async def hold(self, key_id: UUID, amount: Decimal) -> bool: ...

    async def start_request(self, request_id: UUID, key_id: UUID, body: ChatRequest) -> None: ...

    async def add_attempt(
        self, request_id: UUID, number: int, attempt: Attempt, key_id: UUID, held: Decimal
    ) -> None: ...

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

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[AsyncConnection]:
        """One transaction: everything inside is saved together, or not at all."""
        try:
            async with self._pool.connection() as connection:
                yield connection
        except (psycopg.OperationalError, PoolTimeout) as exc:
            logger.error("Could not use the database: %s", type(exc).__name__)
            raise StoreUnavailable from exc

    # --- Keys and budgets ---

    async def create_key(self, name: str, budget_usd: Decimal) -> str:
        """Return the new key. This is the only time that anyone can see it."""
        raw_key = f"tg-{secrets.token_urlsafe(32)}"
        async with self._connection() as connection:
            await connection.execute(
                "INSERT INTO api_keys (name, key_hash, budget_usd) VALUES (%s, %s, %s)",
                (name, hash_key(raw_key), budget_usd),
            )
        return raw_key

    async def list_keys(self) -> list[ApiKey]:
        async with self._connection() as connection:
            cursor = connection.cursor(row_factory=class_row(ApiKey))
            await cursor.execute(f"SELECT {_KEY_COLUMNS} FROM api_keys ORDER BY created_at")
            return await cursor.fetchall()

    async def set_budget(self, name: str, budget_usd: Decimal) -> bool:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "UPDATE api_keys SET budget_usd = %s WHERE name = %s", (budget_usd, name)
            )
            return cursor.rowcount == 1

    async def disable_key(self, name: str) -> bool:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "UPDATE api_keys SET disabled = true WHERE name = %s", (name,)
            )
            return cursor.rowcount == 1

    async def find_key(self, raw_key: str) -> ApiKey | None:
        async with self._connection() as connection:
            cursor = connection.cursor(row_factory=class_row(ApiKey))
            await cursor.execute(
                f"SELECT {_KEY_COLUMNS} FROM api_keys WHERE key_hash = %s AND NOT disabled",
                (hash_key(raw_key),),
            )
            return await cursor.fetchone()

    async def hold(self, key_id: UUID, amount: Decimal) -> bool:
        """Set money aside before a paid call. False means that too little is left.

        The check and the change are one statement, and Postgres locks the row for it. Two
        requests that arrive together can therefore never spend the same money.
        """
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                UPDATE api_keys SET held_usd = held_usd + %(amount)s
                WHERE id = %(id)s AND spent_usd + held_usd + %(amount)s <= budget_usd
                """,
                {"id": key_id, "amount": amount},
            )
            return cursor.rowcount == 1

    async def charge_leftover_holds(self) -> None:
        """Run once when the gateway starts. It assumes that only one gateway is running.

        Money is still held only if the gateway crashed during a paid call. The provider may
        have charged for that call, so we count the held amount as spent.
        """
        async with self._connection() as connection:
            await connection.execute(
                "UPDATE api_keys SET spent_usd = spent_usd + held_usd, held_usd = 0 "
                "WHERE held_usd > 0"
            )

    # --- The request log ---

    async def start_request(self, request_id: UUID, key_id: UUID, body: ChatRequest) -> None:
        async with self._connection() as connection:
            await connection.execute(
                "INSERT INTO requests (id, key_id, model, task_type, private) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    request_id,
                    key_id,
                    body.model,
                    body.task.type if body.task else None,
                    body.private,
                ),
            )

    async def add_attempt(
        self, request_id: UUID, number: int, attempt: Attempt, key_id: UUID, held: Decimal
    ) -> None:
        """Save the try, and swap the held money for the real charge, in one transaction."""
        usage, check = attempt.usage, attempt.check
        async with self._connection() as connection:
            await connection.execute(
                """
                INSERT INTO attempts (
                    request_id, attempt, route, upstream_model, simulated, latency_ms,
                    prompt_tokens, completion_tokens, cost_usd, charged_usd,
                    check_passed, check_reason, check_ms, error
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    attempt.charged_usd,
                    check.passed if check else None,
                    check.reason if check else None,
                    check.duration_ms if check else None,
                    attempt.error,
                ),
            )
            if held or attempt.charged_usd:
                await connection.execute(
                    "UPDATE api_keys SET held_usd = held_usd - %s, spent_usd = spent_usd + %s "
                    "WHERE id = %s",
                    (held, attempt.charged_usd, key_id),
                )

    async def finish_request(self, request_id: UUID, outcome: Outcome, total_ms: float) -> None:
        async with self._connection() as connection:
            await connection.execute(
                "UPDATE requests SET outcome = %s, total_ms = %s WHERE id = %s",
                (outcome, total_ms, request_id),
            )

    async def is_up(self) -> bool:
        try:
            async with self._pool.connection(timeout=2) as connection:
                await connection.execute(b"SELECT 1")
        except (psycopg.Error, PoolTimeout):
            return False
        return True
