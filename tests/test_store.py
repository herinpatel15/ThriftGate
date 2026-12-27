"""Tests the log in a real Postgres. Skipped when Postgres is not running.

Each test works in its own temporary schema, so your real log is never touched.
"""

import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from thriftgate.checks.types import CheckReport
from thriftgate.schemas import Attempt, ChatRequest, Usage
from thriftgate.store import PostgresStore, StoreUnavailable

URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://thriftgate:thriftgate@127.0.0.1:5433/thriftgate"
)


def postgres_is_up():
    try:
        psycopg.connect(URL, connect_timeout=2).close()
    except psycopg.OperationalError:
        return False
    return True


needs_postgres = pytest.mark.skipif(
    not postgres_is_up(), reason="start Postgres: docker compose up -d --wait"
)

REQUEST = ChatRequest(
    model="auto",
    messages=[{"role": "user", "content": "very-private-words"}],
    task={"type": "json"},
    private=True,
)


@pytest.fixture
def database():
    schema = f"test_{uuid4().hex}"
    with psycopg.connect(URL, autocommit=True, row_factory=dict_row) as connection:
        connection.execute(f"CREATE SCHEMA {schema}")
        connection.execute(f"SET search_path TO {schema}")
        yield connection, make_conninfo(URL, options=f"-c search_path={schema}")
        connection.execute(f"DROP SCHEMA {schema} CASCADE")


def use(url, action):
    async def run():
        store = PostgresStore(url)
        await store.open()
        try:
            return await action(store)
        finally:
            await store.close()

    return asyncio.run(run())


@needs_postgres
def test_a_full_request_is_stored(database):
    connection, url = database
    request_id = uuid4()

    async def write(store):
        assert await store.is_up()
        await store.start_request(request_id, REQUEST)
        attempt = Attempt(
            route="local",
            upstream_model="small",
            simulated=False,
            latency_ms=12.5,
            usage=Usage(prompt_tokens=10, completion_tokens=4, total_tokens=14),
            cost_usd=Decimal("0.00000123"),
            check=CheckReport(type="json", passed=False, reason="not valid JSON", duration_ms=0.1),
        )
        await store.add_attempt(request_id, 1, attempt)
        await store.finish_request(request_id, "failed", 13.0)

    use(url, write)
    use(url, write_nothing)  # opening again must keep the data

    request = connection.execute("SELECT * FROM requests").fetchone()
    assert (request["id"], request["model"], request["task_type"]) == (request_id, "auto", "json")
    assert (request["private"], request["outcome"], request["total_ms"]) == (True, "failed", 13.0)
    attempt = connection.execute("SELECT * FROM attempts").fetchone()
    assert (attempt["prompt_tokens"], attempt["completion_tokens"]) == (10, 4)
    assert attempt["cost_usd"] == Decimal("0.00000123")
    assert (attempt["check_passed"], attempt["error"]) == (False, None)
    assert "very-private-words" not in f"{request}{attempt}"


async def write_nothing(store):
    pass


@needs_postgres
def test_unknown_values_stay_empty(database):
    connection, url = database
    request_id = uuid4()

    async def write(store):
        await store.start_request(request_id, REQUEST)
        attempt = Attempt(route="hosted", upstream_model="big", simulated=True, latency_ms=1)
        await store.add_attempt(request_id, 1, attempt)

    use(url, write)
    row = connection.execute("SELECT * FROM attempts").fetchone()
    assert row["cost_usd"] is row["prompt_tokens"] is row["check_passed"] is None


def test_no_postgres_gives_a_clear_message():
    with pytest.raises(StoreUnavailable, match="docker compose up"):
        use("postgresql://nobody@127.0.0.1:1/none", write_nothing)
