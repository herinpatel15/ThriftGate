import pytest
from pydantic import ValidationError

from thriftgate.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def make(**values):
    return Settings(_env_file=None, **values)


def test_default_is_simulated_and_needs_no_key():
    assert make().hosted_mode == "simulated"


def test_real_mode_lists_what_is_missing():
    with pytest.raises(ValidationError, match="HOSTED_MODEL, HOSTED_API_KEY"):
        make(hosted_mode="real", hosted_base_url="https://example.test/v1")


def test_key_is_never_sent_over_plain_http_or_printed():
    with pytest.raises(ValidationError, match="https://") as error:
        make(
            hosted_mode="real",
            hosted_base_url="http://example.test/v1",
            hosted_model="m",
            hosted_api_key="secret-123",
        )
    assert "secret-123" not in str(error.value)


def test_key_is_hidden_when_settings_are_printed():
    assert "secret-123" not in repr(make(hosted_api_key="secret-123"))


def test_values_come_from_environment(monkeypatch):
    monkeypatch.setenv("LOCAL_MODEL", "another-model")
    assert make().local_model == "another-model"
