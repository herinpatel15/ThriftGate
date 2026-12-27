"""The routing rules, tested with fake models: when we move up, and when we must not."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_app import AUTH, FakeBackend, FakeCodeRunner, MemoryStore

from thriftgate.app import create_app
from thriftgate.backends import BackendError
from thriftgate.checks.types import CheckUnavailable
from thriftgate.config import Settings
from thriftgate.router import Prices, Router
from thriftgate.schemas import ChatRequest, Usage

JSON_TASK = {"type": "json"}
BAD, GOOD = "not json", '{"ok": true}'


class Gateway:
    """A gateway with two fake models. The big one costs money, on paper."""

    def __init__(self, local_text=BAD, hosted_text=GOOD, budget="1"):
        self.local = FakeBackend("small", local_text)
        self.hosted = FakeBackend("big", hosted_text)
        self.store = MemoryStore(budget)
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
        with TestClient(self.app, headers=AUTH) as client:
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
    # It may have been billed, so the budget pays the highest possible cost.
    assert gateway.store.spent > 0
    assert gateway.store.held == 0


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


def test_the_hold_covers_a_dense_prompt():
    prices = Prices(Decimal(1_000_000), Decimal(0))  # one dollar per token in
    body = ChatRequest(model="hosted", messages=[{"role": "user", "content": "\u0939\u093f"}])
    assert prices.highest_cost(body) == 6 + 16  # 6 bytes of Hindi text, plus the markers


def test_spending_is_the_real_cost_and_the_hold_is_released():
    gateway = Gateway()
    gateway.ask()
    assert gateway.store.spent == Decimal("0.000032")  # 2 tokens at $1 and 3 at $10 per million
    assert gateway.store.held == 0


@pytest.mark.parametrize("model", ["auto", "local", "hosted"])
def test_a_spent_key_is_stopped_before_any_model_call(model):
    gateway = Gateway(budget="0.01")
    gateway.store.spent = Decimal("0.01")
    response = gateway.ask(model=model)
    assert response.status_code == 402
    assert gateway.calls == (0, 0)


def test_too_little_budget_returns_the_local_answer():
    gateway = Gateway(budget="0.0001")  # 512 tokens out could cost $0.00512
    response = gateway.ask()
    info = response.json()["thriftgate"]
    assert response.status_code == 200
    assert gateway.calls == (1, 0)
    assert (info["over_budget"], info["escalated"], info["route"]) == (True, False, "local")


def test_too_little_budget_refuses_a_hosted_request():
    gateway = Gateway(budget="0.0001")
    assert gateway.ask(model="hosted").status_code == 402
    assert gateway.calls == (0, 0)
    assert gateway.store.outcomes == ["error"]


def test_a_smaller_answer_limit_fits_a_smaller_budget():
    gateway = Gateway(budget="0.0001")
    assert gateway.ask(max_tokens=3).json()["thriftgate"]["escalated"] is True


def test_a_call_the_provider_refused_is_free():
    gateway = Gateway()
    gateway.hosted.error = BackendError("The hosted model returned HTTP 401", maybe_billed=False)
    assert gateway.ask().status_code == 502
    assert (gateway.store.spent, gateway.store.held) == (0, 0)


def test_an_answer_without_token_counts_is_charged_at_the_highest_cost():
    gateway = Gateway()
    gateway.hosted.usage = None
    gateway.ask()
    attempt = gateway.store.attempts[1][1]
    assert attempt.cost_usd is None
    assert gateway.store.spent == attempt.charged_usd > Decimal("0.005")


def test_a_real_hosted_model_without_prices_is_refused():
    backends = {"local": FakeBackend(), "hosted": FakeBackend()}
    with pytest.raises(ValueError, match="needs prices"):
        Router(
            backends=backends,
            code_runner=FakeCodeRunner(),
            store=MemoryStore(),
            hosted_prices=None,
        )
