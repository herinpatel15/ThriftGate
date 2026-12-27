"""Backend tests. MockTransport answers in place of a server, so nothing uses the network."""

import asyncio
import json

import httpx
import pytest

from thriftgate.backends import BackendError, OpenAICompatibleBackend
from thriftgate.schemas import Message

GOOD_REPLY = {
    "choices": [{"message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
}


def ask(handler, *, temperature=None, **options):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            backend = OpenAICompatibleBackend(
                name="hosted",
                client=client,
                base_url="https://example.test/v1/",
                model="big-model",
                **options,
            )
            return await backend.complete(
                [Message(role="user", content="private prompt")], 50, temperature
            )

    return asyncio.run(run())


def test_sends_the_right_request_and_reads_the_reply():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=GOOD_REPLY)

    result = ask(handler, api_key="k", max_tokens_field="max_completion_tokens", temperature=0)

    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"] == {
        "model": "big-model",
        "messages": [{"role": "user", "content": "private prompt"}],
        "max_completion_tokens": 50,
        "temperature": 0,
    }
    assert (result.text, result.finish_reason) == ("Hi", "stop")
    assert result.usage.total_tokens == 4


def test_no_key_means_no_auth_header_and_no_temperature_unless_asked():
    def handler(request):
        assert "authorization" not in request.headers
        assert "temperature" not in json.loads(request.content)
        return httpx.Response(200, json=GOOD_REPLY)

    ask(handler)


def test_missing_usage_stays_unknown_instead_of_zero():
    reply = {"choices": GOOD_REPLY["choices"]}
    assert ask(lambda _: httpx.Response(200, json=reply)).usage is None


def test_upstream_error_does_not_leak_the_prompt():
    with pytest.raises(BackendError, match="HTTP 400") as error:
        ask(lambda _: httpx.Response(400, text="bad input: private prompt"))
    assert "private prompt" not in str(error.value)


@pytest.mark.parametrize(
    ("failure", "status", "maybe_billed"),
    [
        (httpx.ReadTimeout, 504, True),
        (httpx.ReadError, 502, True),
        (httpx.ConnectError, 502, False),
        (httpx.ConnectTimeout, 502, False),
    ],
)
def test_network_failures_become_backend_errors(failure, status, maybe_billed):
    def handler(request):
        raise failure("boom", request=request)

    with pytest.raises(BackendError) as error:
        ask(handler)
    assert error.value.status_code == status
    assert error.value.maybe_billed is maybe_billed


@pytest.mark.parametrize(("status", "maybe_billed"), [(401, False), (429, False), (500, True)])
def test_only_server_errors_may_have_been_billed(status, maybe_billed):
    with pytest.raises(BackendError) as error:
        ask(lambda _: httpx.Response(status))
    assert error.value.maybe_billed is maybe_billed


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": None}]}),
    ],
)
def test_unreadable_replies_become_backend_errors(reply):
    with pytest.raises(BackendError, match="cannot read"):
        ask(lambda _: reply)
