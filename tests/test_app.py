"""API tests with fake models: no model server, no key, no cost."""

import pytest
from fastapi.testclient import TestClient

from thriftgate.app import create_app
from thriftgate.backends import BackendError, Completion, SimulatedBackend
from thriftgate.checks.types import CheckUnavailable, Verdict
from thriftgate.config import Settings
from thriftgate.schemas import Usage


class FakeBackend:
    model = "fake-small"
    simulated = False

    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def complete(self, messages, max_tokens, temperature):
        self.calls += 1
        if self.error:
            raise self.error
        return Completion(
            text=f"echo: {messages[-1].content}",
            finish_reason="stop",
            usage=Usage(prompt_tokens=2, completion_tokens=3, total_tokens=5),
        )

    async def is_up(self):
        return self.error is None


class FakeCodeRunner:
    error = None

    async def run(self, answer, tests):
        if self.error:
            raise self.error
        return Verdict(True, "all tests passed")


@pytest.fixture
def code_runner():
    return FakeCodeRunner()


@pytest.fixture
def local():
    return FakeBackend()


@pytest.fixture
def client(local, code_runner):
    app = create_app(
        Settings(_env_file=None, hosted_mode="simulated"),
        {"local": local, "hosted": SimulatedBackend()},
        code_runner,
    )
    with TestClient(app) as test_client:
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
    assert data["thriftgate"]["upstream_model"] == "fake-small"
    assert data["thriftgate"]["latency_ms"] >= 0


def test_hosted_goes_to_the_hosted_backend_and_says_it_is_simulated(client, local):
    data = chat(client, model="hosted").json()
    assert local.calls == 0
    assert data["thriftgate"]["simulated"] is True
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
        "local": "up",
        "hosted": "simulated",
    }
    local.error = BackendError("down")
    assert client.get("/healthz").json()["local"] == "down"


def test_models_lists_both_routes(client):
    assert [m["id"] for m in client.get("/v1/models").json()["data"]] == ["local", "hosted"]


def test_no_task_means_no_check(client):
    assert chat(client).json()["thriftgate"]["check"] is None


def test_failed_check_still_returns_the_answer(client):
    # Nothing escalates yet. The caller sees the answer and the bad result.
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
