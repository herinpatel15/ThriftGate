"""The routing rules, tested with fake models: when we move up, and when we must not."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_app import FakeBackend, FakeCodeRunner, MemoryStore

from thriftgate.app import create_app
from thriftgate.backends import BackendError
from thriftgate.checks.types import CheckUnavailable
from thriftgate.config import Settings
from thriftgate.router import Prices
from thriftgate.schemas import Usage

JSON_TASK = {"type": "json"}
BAD, GOOD = "not json", '{"ok": true}'


class Gateway:
    """A gateway with two fake models. The big one costs money, on paper."""

    def __init__(self, local_text=BAD, hosted_text=GOOD):
        self.local = FakeBackend("small", local_text)
        self.hosted = FakeBackend("big", hosted_text)
        self.store = MemoryStore()
        self.runner = FakeCodeRunner()
        settings = Settings(
            _env_file=None,
            hosted_mode="simulated",
            hosted_input_usd_per_mtok=1,
            hosted_output_usd_per_mtok=10,
        )
        backends = {"local": self.local, "hosted": self.hosted}
        self.app = create_app(settings, backends, self.runner, self.store)

    def ask(self, model="auto", task=JSON_TASK, **extra):
        body = {
            "model": model,
            "messages": [{"role": "user", "content": "private words"}],
            "task": task,
            **extra,
        }
        with TestClient(self.app) as client:
            return client.post("/v1/chat/completions", json=body)

    @property
    def calls(self):
        return (self.local.calls, self.hosted.calls)


def test_good_local_answer_never_uses_the_hosted_model():
    gateway = Gateway(local_text=GOOD)
    info = gateway.ask().json()["thriftgate"]
    assert gateway.calls == (1, 0)
    assert (info["route"], info["escalated"], info["cost_usd"]) == ("local", False, 0)
    assert gateway.store.outcomes == ["passed"]


def test_failed_check_moves_up_once_and_returns_the_hosted_answer():
    gateway = Gateway()
    data = gateway.ask().json()
    info = data["thriftgate"]
    assert gateway.calls == (1, 1)
    assert data["choices"][0]["message"]["content"] == GOOD
    assert (info["route"], info["escalated"]) == ("hosted", True)
    assert [a["check"]["passed"] for a in info["attempts"]] == [False, True]
    assert info["cost_usd"] == pytest.approx((2 * 1 + 3 * 10) / 1_000_000)
    assert gateway.store.outcomes == ["passed"]
    assert [number for number, _ in gateway.store.attempts] == [1, 2]


def test_when_both_fail_we_stop_and_say_so():
    gateway = Gateway(hosted_text=BAD)
    info = gateway.ask().json()["thriftgate"]
    assert gateway.calls == (1, 1)
    assert info["check"]["passed"] is False
    assert gateway.store.outcomes == ["failed"]


@pytest.mark.parametrize("model", ["local", "hosted"])
def test_a_fixed_choice_never_moves(model):
    gateway = Gateway(hosted_text=BAD)
    gateway.ask(model=model)
    assert gateway.calls == ((1, 0) if model == "local" else (0, 1))


def test_auto_without_a_task_stays_local():
    gateway = Gateway()
    assert gateway.ask(task=None).status_code == 200
    assert gateway.calls == (1, 0)
    assert gateway.store.outcomes == ["unchecked"]


def test_private_request_stays_local_even_when_the_check_fails():
    gateway = Gateway()
    response = gateway.ask(private=True)
    info = response.json()["thriftgate"]
    assert response.status_code == 200
    assert gateway.calls == (1, 0)
    assert (info["kept_private"], info["escalated"]) == (True, False)
    assert info["check"]["passed"] is False


def test_private_request_to_the_hosted_model_is_refused():
    gateway = Gateway()
    assert gateway.ask(model="hosted", private=True).status_code == 403
    assert gateway.calls == (0, 0)


def test_a_broken_local_model_does_not_cause_a_paid_call():
    gateway = Gateway()
    gateway.local.error = BackendError("Cannot reach the local model. Is it running?")
    assert gateway.ask().status_code == 502
    assert gateway.calls == (1, 0)
    assert gateway.store.outcomes == ["error"]
    assert "Cannot reach" in gateway.store.attempts[0][1].error


def test_a_check_that_cannot_run_does_not_cause_a_paid_call():
    gateway = Gateway()
    gateway.runner.error = CheckUnavailable("Docker is not installed")
    assert gateway.ask(task={"type": "code", "tests": "assert True"}).status_code == 503
    assert gateway.calls == (1, 0)
    # The model did answer, so its tokens are still logged.
    assert gateway.store.attempts[0][1].usage.total_tokens == 5


def test_a_failed_hosted_call_has_unknown_cost_not_zero():
    gateway = Gateway()
    gateway.hosted.error = BackendError("The hosted model took too long", status_code=504)
    assert gateway.ask().status_code == 504
    assert gateway.store.attempts[1][1].cost_usd is None


def test_no_log_means_no_model_call():
    gateway = Gateway()
    gateway.store.fail_on = "start"
    assert gateway.ask().status_code == 503
    assert gateway.calls == (0, 0)


def test_if_the_first_try_cannot_be_logged_we_do_not_pay_for_a_second():
    gateway = Gateway()
    gateway.store.fail_on = "attempt"
    assert gateway.ask().status_code == 503
    assert gateway.calls == (1, 0)


def test_price_calculation_by_hand():
    # 1,000 tokens in at $2 and 500 out at $10 per million: 0.002 + 0.005 dollars.
    usage = Usage(prompt_tokens=1000, completion_tokens=500, total_tokens=1500)
    assert Prices(Decimal(2), Decimal(10)).cost(usage) == Decimal("0.007")
