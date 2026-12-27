"""Runs real code in real Docker containers. Skipped when Docker or the image is missing."""

import asyncio
import subprocess

import pytest

from thriftgate.checks.code_check import DockerCodeRunner
from thriftgate.checks.types import CheckUnavailable

IMAGE = "python:3.13-alpine"
TESTS = "assert add(2, 3) == 5\nassert add(-1, 1) == 0"
GOOD = "def add(a, b):\n    return a + b\n"


def image_is_ready():
    try:
        command = ["docker", "image", "inspect", IMAGE]
        return subprocess.run(command, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_docker = pytest.mark.skipif(
    not image_is_ready(), reason=f"start Docker, then run: docker pull {IMAGE}"
)


def run(answer, tests=TESTS, image=IMAGE, timeout=5):
    return asyncio.run(DockerCodeRunner(image=image, timeout_seconds=timeout).run(answer, tests))


@needs_docker
@pytest.mark.parametrize("answer", [GOOD, f"Sure!\n```python\n{GOOD}```\nDone.", GOOD + "print(1)"])
def test_correct_code_passes(answer):
    assert run(answer).passed


@needs_docker
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("def add(a, b):\n    return a - b", "a test failed (AssertionError)"),
        ("def plus(a, b):\n    return a + b", "a test failed (NameError)"),
        ("def add(a, b) return a + b", "the code does not run (SyntaxError)"),
        ("raise SystemExit(0)", "the code does not run (SystemExit)"),
        ("import os\nos._exit(0)", "the code stopped before the tests finished"),
        ("import os\nos._exit(125)", "the code stopped before the tests finished"),
        ("x = 'a' * 10**10", "the code used too much time or memory"),
    ],
)
def test_bad_code_fails_with_a_reason(answer, reason):
    verdict = run(answer)
    assert (verdict.passed, verdict.reason) == (False, reason)


@needs_docker
def test_endless_loop_is_stopped():
    verdict = run("while True: pass", timeout=2)
    assert (verdict.passed, verdict.reason) == (False, "the code used too much time or memory")


@needs_docker
def test_no_network_no_file_writes_and_not_root():
    probe = """
import os, socket
def blocked(action):
    try:
        action()
    except OSError:
        return True
    return False
network = blocked(lambda: socket.create_connection(("1.1.1.1", 53), timeout=2))
writing = blocked(lambda: open("/tmp/x", "w"))
"""
    assert run(probe, "assert network and writing and os.getuid() != 0").passed


@needs_docker
def test_missing_image_is_unavailable_not_failed():
    with pytest.raises(CheckUnavailable, match="docker pull"):
        run(GOOD, image="thriftgate-no-such-image:none")


@needs_docker
def test_stopped_docker_is_unavailable_not_failed(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/thriftgate-no-docker-here.sock")
    with pytest.raises(CheckUnavailable, match="Is Docker running"):
        run(GOOD)


def test_missing_docker_is_unavailable_not_failed(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(CheckUnavailable, match="not installed"):
        run(GOOD)


@needs_docker
def test_no_containers_are_left_behind():
    run(GOOD)
    command = ["docker", "ps", "--all", "--quiet", "--filter", "name=thriftgate-"]
    assert subprocess.run(command, capture_output=True, text=True).stdout == ""
