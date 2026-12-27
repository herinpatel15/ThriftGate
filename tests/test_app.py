"""API tests with fake models: no model server, no key, no cost."""

from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from thriftgate.app import create_app
from thriftgate.backends import BackendError, Completion, SimulatedBackend
from thriftgate.checks.types import CheckUnavailable, Verdict
from thriftgate.config import Settings
from thriftgate.schemas import Usage
from thriftgate.store import ApiKey, StoreUnavailable

KEY = "tg-test"
AUTH = {"Authorization": f"Bearer {KEY}"}


class FakeBackend:
    simulated = False

    def __init__(self, model="fake-small", text=None):
        self.model = model
        self.text = text
        self.usage = Usage(prompt_tokens=2, completion_tokens=3, total_tokens=5)
        self.error = None
        self.calls = 0

    async def complete(self, messages, max_tokens, temperature):
        self.calls += 1
        if self.error:
            raise self.error
        return Completion(
            text=self.text or f"echo: {messages[-1].content}",
            finish_reason="stop",
            usage=self.usage,
        )

    async def is_up(self):
        return self.error is None


class FakeCodeRunner:
    error = None

    async def run(self, answer, tests):
        if self.error:
            raise self.error
        return Verdict(True, "all tests passed")


class MemoryStore:
    """Keeps the log and one key in memory, so tests can look at what would be written."""

    def __init__(self, budget="1"):
        self.budget, self.spent, self.held = Decimal(budget), Decimal(0), Decimal(0)
        self.requests, self.attempts, self.outcomes = [], [], []
        self.fail_on = None

    def _maybe_fail(self, step):
        if self.fail_on == step:
            raise StoreUnavailable

    async def find_key(self, raw_key):
        if raw_key != KEY:
            return None
        return ApiKey(uuid4(), "test", self.budget, self.spent, self.held, False)

    async def hold(self, key_id, amount):
        if self.spent + self.held + amount > self.budget:
            return False
        self.held += amount
        return True

    async def start_request(self, request_id, key_id, body):
        self._maybe_fail("start")
        self.requests.append(body)

    async def add_attempt(self, request_id, number, attempt, key_id, held):
        self._maybe_fail("attempt")
        self.held -= held
        self.spent += attempt.charged_usd
        self.attempts.append((number, attempt))

    async def finish_request(self, request_id, outcome, total_ms):
        self.outcomes.append(outcome)

    async def is_up(self):
        return self.fail_on is None


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def code_runner():
    return FakeCodeRunner()


@pytest.fixture
def local():
    return FakeBackend()


@pytest.fixture
def client(local, code_runner, store):
    app = create_app(
        Settings(_env_file=None, hosted_mode="simulated"),
        {"local": local, "hosted": SimulatedBackend()},
        code_runner,
        store,
    )
    with TestClient(app, headers=AUTH) as test_client:
        yield test_client


def chat(client, **changes):
    body = {"model": "local", "messages": [{"role": "user", "content": "hello"}], **changes}
    return client.post("/v1/chat/completions", json=body)


def test_local_answer_has_text_tokens_and_time(client):
    response = chat(client)
    data = response.json()
    assert response.status_code == 200
    assert data["choices"][0]["message"] == {"role": "assistant", "content": "echo: hello"}
    assert data["usage"]["total_tokens"] == 5
    assert data["thriftgate"]["route"] == "local"
    [attempt] = data["thriftgate"]["attempts"]
    assert attempt["upstream_model"] == "fake-small"
    assert attempt["latency_ms"] >= 0
    assert data["thriftgate"]["cost_usd"] == 0


def test_hosted_goes_to_the_hosted_backend_and_says_it_is_simulated(client, local):
    data = chat(client, model="hosted").json()
    assert local.calls == 0
    assert data["thriftgate"]["attempts"][0]["simulated"] is True
    assert data["thriftgate"]["cost_usd"] is None
    assert data["choices"][0]["message"]["content"].startswith("[SIMULATED]")
    assert data["usage"] is None


@pytest.mark.parametrize(
    "bad",
    [{"model": "gpt"}, {"messages": []}, {"max_tokens": 0}, {"stream": True}, {"tools": []}],
)
def test_bad_requests_never_reach_a_model(client, local, bad):
    assert chat(client, **bad).status_code == 422
    assert local.calls == 0


def test_backend_failure_is_a_clear_error(client, local):
    local.error = BackendError("Cannot reach the local model. Is it running?")
    response = chat(client)
    assert response.status_code == 502
    assert "Is it running?" in response.json()["error"]["message"]


def test_health_shows_when_the_local_model_is_down(client, local):
    assert client.get("/healthz").json() == {
        "gateway": "up",
        "database": "up",
        "local": "up",
        "hosted": "simulated",
    }
    local.error = BackendError("down")
    assert client.get("/healthz").json()["local"] == "down"


def test_models_lists_every_choice(client):
    assert [m["id"] for m in client.get("/v1/models").json()["data"]] == [
        "auto",
        "local",
        "hosted",
    ]


def test_no_task_means_no_check(client):
    assert chat(client).json()["thriftgate"]["check"] is None


def test_failed_check_still_returns_the_answer(client):
    # "local" means only local, so nothing escalates.
    response = chat(client, task={"type": "json"})
    check = response.json()["thriftgate"]["check"]
    assert response.status_code == 200
    assert (check["type"], check["passed"]) == ("json", False)


def test_quote_task_is_checked_against_its_source(client):
    task = {"type": "quote", "source": "They wrote echo: hello on the wall", "min_words": 2}
    assert chat(client, task=task).json()["thriftgate"]["check"]["passed"] is True


def test_code_task_uses_the_code_runner(client):
    check = chat(client, task={"type": "code", "tests": "assert True"}).json()["thriftgate"][
        "check"
    ]
    assert (check["type"], check["passed"]) == ("code", True)


def test_a_check_that_cannot_run_is_an_error_not_a_failed_check(client, code_runner):
    code_runner.error = CheckUnavailable("Docker is not installed")
    response = chat(client, task={"type": "code", "tests": "assert True"})
    assert response.status_code == 503
    assert response.json()["error"]["type"] == "check_unavailable"


@pytest.mark.parametrize(
    "task",
    [
        {"type": "poem"},
        {"type": "json", "json_schema": {"type": "nonsense"}},
        {"type": "quote"},
        {"type": "code", "tests": "assert ("},
        {"type": "code", "tests": "# only a comment"},
    ],
)
def test_bad_tasks_never_reach_a_model(client, local, task):
    assert chat(client, task=task).status_code == 422
    assert local.calls == 0


@pytest.mark.parametrize("header", [None, "Bearer tg-wrong", "Bearer ", KEY])
def test_a_missing_or_wrong_key_is_refused(client, local, header):
    del client.headers["Authorization"]
    if header:
        client.headers["Authorization"] = header
    response = chat(client)
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "invalid_key"
    assert local.calls == 0
