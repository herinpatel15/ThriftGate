"""Check 1: is the answer valid JSON, with the shape the caller asked for?"""

import json

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import Unresolvable

from thriftgate.checks.types import CheckUnavailable, JsonTask, Verdict


def _reject_constant(name: str) -> None:
    # Python accepts NaN and Infinity, but they are not part of JSON.
    raise ValueError(f"{name} is not JSON")


def check_json(answer: str, task: JsonTask) -> Verdict:
    try:
        value = json.loads(answer, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        return Verdict(False, f"not valid JSON (line {exc.lineno}, column {exc.colno})")
    except (ValueError, RecursionError):
        return Verdict(False, "not valid JSON")

    if task.json_schema is None:
        return Verdict(True, "valid JSON")

    # The empty registry stops a schema from making us download other schemas.
    validator = Draft202012Validator(task.json_schema, registry=Registry())
    try:
        error = next(validator.iter_errors(value), None)
    except Unresolvable as exc:
        raise CheckUnavailable("The json_schema uses a $ref that cannot be found") from exc
    if error is None:
        return Verdict(True, "valid JSON that matches the schema")
    # Name the broken rule, but not the value, which could be private.
    return Verdict(False, f"JSON does not match the schema (rule: {error.validator})")
