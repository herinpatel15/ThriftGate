"""Check 3: does the model's code pass the caller's tests?

Code written by a model is not trusted, so it never runs on this machine directly. It
runs in a new Docker container with no network, no access to your files, and limits on
memory, processes and time. The container is deleted afterwards.
"""

import asyncio
import json
import re
import secrets
from typing import Protocol

from thriftgate.checks.types import CheckUnavailable, Verdict

# This small program runs inside the container. It reads the code and tests, runs them,
# and prints two lines: the token when it starts, then the result as JSON. If the token is
# missing, the container never started. If only the result is missing, the code stopped it.
_DRIVER = """
import json, os, sys, types

job = json.load(sys.stdin)
out = os.dup(1)
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, 1)
os.dup2(null, 2)
os.write(out, job["token"].encode() + b"\\n")

def finish(passed, reason):
    os.write(out, json.dumps({"passed": passed, "reason": reason}).encode())
    os._exit(0)

module = types.ModuleType("solution")
sys.modules["solution"] = module
for part in ("code", "tests"):
    try:
        exec(compile(job[part], part, "exec"), module.__dict__)
    except BaseException as error:
        where = "the code does not run" if part == "code" else "a test failed"
        finish(False, f"{where} ({type(error).__name__})")
finish(True, "all tests passed")
"""

_FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


def extract_code(answer: str) -> str:
    """Take the first ``` block, because models usually wrap code in one."""
    match = _FENCE.search(answer)
    return match.group(1) if match else answer


class CodeRunner(Protocol):
    async def run(self, answer: str, tests: str) -> Verdict: ...


class DockerCodeRunner:
    # Extra time for Docker itself to start and stop the container.
    _DOCKER_GRACE_SECONDS = 20

    def __init__(self, *, image: str, timeout_seconds: int) -> None:
        self._image = image
        self._timeout = timeout_seconds

    def _command(self, name: str) -> list[str]:
        return [
            "docker", "run", "--rm", "--interactive", "--init",
            "--name", name,
            "--pull", "never",
            "--log-driver", "none",
            "--network", "none",
            "--read-only",
            "--user", "65534:65534",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--memory", "256m",
            "--memory-swap", "256m",
            "--pids-limit", "64",
            "--cpus", "1",
            self._image,
            "timeout", "-s", "KILL", str(self._timeout),
            "python", "-I", "-c", _DRIVER,
        ]  # fmt: skip

    async def run(self, answer: str, tests: str) -> Verdict:
        name = f"thriftgate-{secrets.token_hex(8)}"
        token = secrets.token_hex(16)
        job = json.dumps({"token": token, "code": extract_code(answer), "tests": tests})
        try:
            process = await asyncio.create_subprocess_exec(
                *self._command(name),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise CheckUnavailable("Docker is not installed, so code cannot be checked") from exc

        try:
            output, _ = await asyncio.wait_for(
                process.communicate(job.encode()), self._timeout + self._DOCKER_GRACE_SECONDS
            )
        except TimeoutError as exc:
            raise CheckUnavailable("Docker did not answer in time") from exc
        finally:
            # Also runs when the caller disconnects, so no container is left behind.
            if process.returncode is None:
                await self._remove(name, process)

        # Docker's exit codes differ between its own errors, so look for our start line.
        started, _, result = output.partition(b"\n")
        if started != token.encode():
            raise CheckUnavailable(
                f"Docker could not start the check. Is Docker running? "
                f"Did you run: docker pull {self._image}"
            )
        if process.returncode == 137:  # stopped by the time limit or the memory limit
            return Verdict(False, "the code used too much time or memory")
        try:
            data = json.loads(result)
            return Verdict(data["passed"] is True, str(data["reason"]))
        except (ValueError, KeyError, TypeError):
            return Verdict(False, "the code stopped before the tests finished")

    @staticmethod
    async def _remove(name: str, process: asyncio.subprocess.Process) -> None:
        process.kill()
        cleanup = await asyncio.create_subprocess_exec(
            "docker", "rm", "--force", name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            await asyncio.wait_for(cleanup.wait(), 10)
        except TimeoutError:
            cleanup.kill()
