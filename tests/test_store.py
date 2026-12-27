"""Tests the log in a real Postgres. Skipped when Postgres is not running.

Each test works in its own temporary schema, so your real log is never touched.
"""

import argparse
import asyncio
import os
from decimal import Decimal
from importlib.resources import files
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from thriftgate.checks.types import CheckReport
from thriftgate.keys import dollars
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
        key = await new_key(store)
        await store.start_request(request_id, key.id, REQUEST)
        attempt = Attempt(
            route="local",
            upstream_model="small",
            simulated=False,
            latency_ms=12.5,
            usage=Usage(prompt_tokens=10, completion_tokens=4, total_tokens=14),
            cost_usd=Decimal("0.00000123"),
            check=CheckReport(type="json", passed=False, reason="not valid JSON", duration_ms=0.1),
        )
        await store.add_attempt(request_id, 1, attempt, key.id, Decimal(0))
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


async def new_key(store, budget="1"):
    return await store.find_key(await store.create_key("test", Decimal(budget)))


async def write_nothing(store):
    pass


@needs_postgres
def test_unknown_values_stay_empty(database):
    connection, url = database
    request_id = uuid4()

    async def write(store):
        key = await new_key(store)
        await store.start_request(request_id, key.id, REQUEST)
        attempt = Attempt(route="hosted", upstream_model="big", simulated=True, latency_ms=1)
        await store.add_attempt(request_id, 1, attempt, key.id, Decimal(0))

    use(url, write)
    row = connection.execute("SELECT * FROM attempts").fetchone()
    assert row["cost_usd"] is row["prompt_tokens"] is row["check_passed"] is None


def test_no_postgres_gives_a_clear_message():
    with pytest.raises(StoreUnavailable, match="docker compose up"):
        use("postgresql://nobody@127.0.0.1:1/none", write_nothing)


@needs_postgres
def test_many_requests_at_once_cannot_pass_the_budget(database):
    _, url = database

    async def race(store):
        key = await new_key(store, budget="0.50")
        results = await asyncio.gather(*(store.hold(key.id, Decimal("0.10")) for _ in range(20)))
        return results, (await store.list_keys())[0]

    results, key = use(url, race)
    assert results.count(True) == 5
    assert key.held_usd == Decimal("0.50")


@needs_postgres
def test_the_real_charge_replaces_the_hold(database):
    _, url = database

    async def spend(store):
        key = await new_key(store)
        request_id = uuid4()
        await store.start_request(request_id, key.id, REQUEST)
        assert await store.hold(key.id, Decimal("0.4"))
        attempt = Attempt(
            route="hosted",
            upstream_model="big",
            simulated=False,
            latency_ms=1,
            charged_usd=Decimal("0.1"),
        )
        await store.add_attempt(request_id, 1, attempt, key.id, Decimal("0.4"))
        return (await store.list_keys())[0]

    key = use(url, spend)
    assert (key.spent_usd, key.held_usd) == (Decimal("0.1"), 0)


@needs_postgres
def test_money_held_during_a_crash_counts_as_spent(database):
    _, url = database

    async def crash_and_restart(store):
        key = await new_key(store)
        await store.hold(key.id, Decimal("0.3"))
        await store.charge_leftover_holds()
        return (await store.list_keys())[0]

    key = use(url, crash_and_restart)
    assert (key.spent_usd, key.held_usd) == (Decimal("0.3"), 0)


@needs_postgres
def test_keys_are_hashed_and_can_be_changed_or_disabled(database):
    connection, url = database

    async def change(store):
        raw_key = await store.create_key("me", Decimal(1))
        assert await store.find_key(raw_key + "x") is None
        assert await store.set_budget("me", Decimal(2))
        assert (await store.find_key(raw_key)).budget_usd == 2
        assert await store.disable_key("me")
        assert await store.find_key(raw_key) is None
        assert not await store.disable_key("nobody")
        return raw_key

    raw_key = use(url, change)
    row = connection.execute("SELECT * FROM api_keys").fetchone()
    assert raw_key.startswith("tg-")
    assert raw_key not in str(row) and raw_key.encode() not in row["key_hash"]


@needs_postgres
def test_a_log_from_milestone_3_is_upgraded_and_kept(database):
    connection, url = database
    old_schema = files("thriftgate").joinpath("schema.sql").read_text().split("-- Milestone 4")[0]
    connection.execute(old_schema)
    connection.execute(
        "INSERT INTO requests (id, model, private) VALUES (%s, 'auto', false)", (uuid4(),)
    )
    use(url, write_nothing)
    row = connection.execute("SELECT * FROM requests").fetchone()
    assert (row["model"], row["key_id"]) == ("auto", None)


def test_dollar_amounts_must_be_positive():
    assert dollars("1.50") == Decimal("1.50")
    for bad in ("0", "-1", "nan", "inf", "abc", "1000000"):
        with pytest.raises(argparse.ArgumentTypeError):
            dollars(bad)
