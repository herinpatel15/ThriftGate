"""What a caller can ask us to check, and what a check says back."""

import ast
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator


class JsonTask(BaseModel):
    """The answer must be JSON. With a json_schema, it must also have the right shape."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["json"]
    json_schema: dict[str, Any] | None = None

    @field_validator("json_schema")
    @classmethod
    def schema_must_be_usable(cls, schema: dict[str, Any] | None) -> dict[str, Any] | None:
        if schema is not None:
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                raise ValueError(f"not a valid JSON Schema: {exc.message}") from exc
        return schema


class QuoteTask(BaseModel):
    """The answer must be an exact quote from `source`."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["quote"]
    source: str = Field(min_length=1)
    # Without a minimum, one common word such as "the" would count as a quote.
    min_words: int = Field(default=3, ge=1)


class CodeTask(BaseModel):
    """The answer must be Python code that passes `tests` (plain assert lines)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["code"]
    tests: str

    @field_validator("tests")
    @classmethod
    def tests_must_be_real_code(cls, tests: str) -> str:
        # Broken tests are the caller's mistake. Do not blame the model for them.
        try:
            has_code = bool(ast.parse(tests).body)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            raise ValueError("tests must be valid Python") from exc
        if not has_code:
            raise ValueError("tests must contain at least one line of code")
        return tests


Task = Annotated[JsonTask | QuoteTask | CodeTask, Field(discriminator="type")]


@dataclass(frozen=True)
class Verdict:
    """Pass or fail. The reason never repeats the answer, so it is safe to log later."""

    passed: bool
    reason: str


class CheckReport(BaseModel):
    type: Literal["json", "quote", "code"]
    passed: bool
    reason: str
    duration_ms: float


class CheckUnavailable(Exception):
    """The check could not run, so we do not know if the answer is good.

    This is not the same as a failed check. A failed check will send the request to the
    paid model, and a stopped Docker must not cost money.
    """
