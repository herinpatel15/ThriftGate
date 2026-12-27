"""Settings, read from environment variables or a local .env file."""

from decimal import Decimal
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # hide_input_in_errors stops a bad setting from printing the API key.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    local_base_url: str = "http://127.0.0.1:8081/v1"
    local_model: str = "qwen3.5-2b"

    hosted_mode: Literal["simulated", "real"] = "simulated"
    hosted_base_url: str = ""
    hosted_model: str = ""
    hosted_api_key: SecretStr = SecretStr("")
    hosted_max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"

    # US dollars per million tokens, from the provider's price page.
    hosted_input_usd_per_mtok: Decimal | None = Field(default=None, ge=0)
    hosted_output_usd_per_mtok: Decimal | None = Field(default=None, ge=0)

    # The default matches compose.yaml. It is a SecretStr because it holds a password.
    database_url: SecretStr = SecretStr(
        "postgresql://thriftgate:thriftgate@127.0.0.1:5433/thriftgate"
    )

    code_check_image: str = "python:3.13-alpine"
    code_check_timeout_seconds: int = Field(default=10, ge=1, le=120)

    request_timeout_seconds: float = Field(default=120, gt=0)

    @field_validator("local_base_url")
    @classmethod
    def local_must_mean_this_machine(cls, url: str) -> str:
        """Private requests rely on this: "local" must never be another computer."""
        if urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("LOCAL_BASE_URL must point to this machine, such as 127.0.0.1")
        return url

    @model_validator(mode="after")
    def check_hosted(self) -> Self:
        """Stop at startup, not at the first request, when a setting is missing."""
        if self.hosted_mode == "simulated":
            return self
        missing = [
            name
            for name, value in {
                "HOSTED_BASE_URL": self.hosted_base_url,
                "HOSTED_MODEL": self.hosted_model,
                "HOSTED_API_KEY": self.hosted_api_key.get_secret_value(),
            }.items()
            if not value.strip()
        ]
        # Without prices we could not report cost, or stop a budget in time.
        if self.hosted_input_usd_per_mtok is None:
            missing.append("HOSTED_INPUT_USD_PER_MTOK")
        if self.hosted_output_usd_per_mtok is None:
            missing.append("HOSTED_OUTPUT_USD_PER_MTOK")
        if missing:
            raise ValueError(f"HOSTED_MODE=real also needs: {', '.join(missing)}")
        if not self.hosted_base_url.startswith("https://"):
            raise ValueError("HOSTED_BASE_URL must start with https:// to protect your API key")
        return self
