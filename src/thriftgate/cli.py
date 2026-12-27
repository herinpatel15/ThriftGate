"""The `thriftgate` command."""

import argparse
import sys
from pathlib import Path

import uvicorn

from thriftgate import __version__, keys, replay
from thriftgate.resources import data_path

USAGE = """usage: thriftgate <command> [options]

commands:
  init     write .env and compose.yaml into this folder
  serve    start the gateway on this computer
  keys     create and manage gateway keys
  replay   compare local only, hosted only and routed

Run "thriftgate <command> --help" for the options of a command.
"""


def init(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="thriftgate init", description="Write the starting files. Nothing is overwritten."
    )
    parser.parse_args(argv)
    for source, target in ((".env.example", ".env"), ("compose.yaml", "compose.yaml")):
        path = Path(target)
        if path.exists():
            print(f"{target} already exists, so it was not changed.")
        else:
            path.write_bytes(data_path(source).read_bytes())
            print(f"Created {target}")
    print("\n.env can hold your provider key. Never commit it.")
    print("Next: docker compose up -d --wait")
    return 0


def serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="thriftgate serve", description="Start the gateway. Only this computer can reach it."
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    # Always 127.0.0.1: the gateway has no HTTPS, so it must not be open to a network.
    uvicorn.run("thriftgate.app:create_app", factory=True, host="127.0.0.1", port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    commands = {"init": init, "serve": serve, "keys": keys.main, "replay": replay.main}
    if argv[:1] == ["--version"]:
        print(f"thriftgate {__version__}")
        return 0
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE, end="")
        return 0
    if argv[0] not in commands:
        print(f"Unknown command: {argv[0]}\n\n{USAGE}", end="", file=sys.stderr)
        return 2
    return commands[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main())
