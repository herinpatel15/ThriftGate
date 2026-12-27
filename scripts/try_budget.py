"""Show a budget running out. Nothing here is real money.

The hosted model is a PRETEND one with PRETEND prices, so this costs nothing and needs no
provider key. The budget rules and Postgres are the real ones. The demo works in its own
temporary database schema, so your log and your keys are not touched.
"""

import asyncio
import sys
from decimal import Decimal
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from thriftgate.app import create_app
from thriftgate.backends import Completion, SimulatedBackend
from thriftgate.config import Settings
from thriftgate.schemas import Usage
from thriftgate.store import PostgresStore

BUDGET = Decimal("0.0050")


class PretendPaidModel:
    model = "pretend-paid"
    simulated = False  # so that the budget treats it like a real one

    async def complete(self, messages, max_tokens, temperature):
        usage = Usage(prompt_tokens=20, completion_tokens=100, total_tokens=120)
        return Completion(text="pretend answer", finish_reason="stop", usage=usage)

    async def is_up(self):
        return True


async def create_demo_key(url: str) -> str:
    store = PostgresStore(url)
    await store.open()
    try:
        return await store.create_key("demo", BUDGET)
    finally:
        await store.close()


def main() -> int:
    url = Settings().database_url.get_secret_value()
    schema = f"demo_{uuid4().hex}"
    try:
        admin = psycopg.connect(url, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError:
        print("Cannot reach Postgres. Start it with: docker compose up -d --wait")
        return 1

    with admin:
        admin.execute(f"CREATE SCHEMA {schema}")
        try:
            demo_url = make_conninfo(url, options=f"-c search_path={schema}")
            key = asyncio.run(create_demo_key(demo_url))
            settings = Settings(
                _env_file=None,
                hosted_mode="simulated",
                database_url=demo_url,
                hosted_input_usd_per_mtok=1,
                hosted_output_usd_per_mtok=10,
            )
            backends = {"local": SimulatedBackend(), "hosted": PretendPaidModel()}
            print(f"PRETEND prices. Budget for this key: ${BUDGET}")
            with TestClient(create_app(settings, backends)) as client:
                for number in range(1, 7):
                    response = client.post(
                        "/v1/chat/completions",
                        headers={"Authorization": f"Bearer {key}"},
                        json={
                            "model": "hosted",
                            "max_tokens": 200,
                            "messages": [{"role": "user", "content": "hello"}],
                        },
                    )
                    data = response.json()
                    if response.status_code == 200:
                        result = f"answered, cost ${data['thriftgate']['cost_usd']}"
                    else:
                        result = f"STOPPED {response.status_code}: {data['error']['message']}"
                    spent = admin.execute(f"SELECT spent_usd FROM {schema}.api_keys").fetchone()[0]
                    print(f"  request {number}: {result} (spent so far: ${spent})")
        finally:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
