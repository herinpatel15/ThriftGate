"""Settings, read from environment variables or a local .env file."""

from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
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

    code_check_image: str = "python:3.13-alpine"
    code_check_timeout_seconds: int = Field(default=10, ge=1, le=120)

    request_timeout_seconds: float = Field(default=120, gt=0)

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
        if missing:
            raise ValueError(f"HOSTED_MODE=real also needs: {', '.join(missing)}")
        if not self.hosted_base_url.startswith("https://"):
            raise ValueError("HOSTED_BASE_URL must start with https:// to protect your API key")
        return self
