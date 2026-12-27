"""Create and manage gateway keys: thriftgate keys --help"""

import argparse
import asyncio
import sys
from decimal import Decimal, InvalidOperation

from psycopg.errors import UniqueViolation

from thriftgate.config import Settings
from thriftgate.store import PostgresStore, StoreUnavailable


def dollars(text: str) -> Decimal:
    try:
        amount = Decimal(text)
    except InvalidOperation:
        amount = Decimal(0)
    # The upper limit is what the database column can hold.
    if not (amount.is_finite() and Decimal("0.00000001") <= amount < 1_000_000):
        raise argparse.ArgumentTypeError("must be a dollar amount above 0, such as 1.50")
    return amount


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="thriftgate keys", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create", help="make a new key and print it once")
    create.add_argument("--name", required=True)
    create.add_argument("--budget-usd", required=True, type=dollars)

    commands.add_parser("list", help="show every key with its budget and spending")

    budget = commands.add_parser("set-budget", help="change the total budget of a key")
    budget.add_argument("--name", required=True)
    budget.add_argument("--budget-usd", required=True, type=dollars)

    disable = commands.add_parser("disable", help="stop a key from working")
    disable.add_argument("--name", required=True)
    return parser


async def run(args: argparse.Namespace, database_url: str) -> int:
    store = PostgresStore(database_url)
    await store.open()
    try:
        if args.command == "create":
            try:
                key = await store.create_key(args.name, args.budget_usd)
            except UniqueViolation:
                print(f"A key named {args.name} already exists.", file=sys.stderr)
                return 1
            # Only the key goes to stdout, so that $(...) in a shell can capture it.
            print(f"Created {args.name}. The key is shown only once.", file=sys.stderr)
            print(key)
            return 0

        if args.command == "list":
            print(f"{'name':<20} {'budget':>14} {'spent':>14} {'held':>14}  status")
            for key in await store.list_keys():
                status = "disabled" if key.disabled else "active"
                if not key.disabled and key.spent_usd >= key.budget_usd:
                    status = "budget spent"
                print(
                    f"{key.name:<20} {key.budget_usd:>14.8f} {key.spent_usd:>14.8f} "
                    f"{key.held_usd:>14.8f}  {status}"
                )
            return 0

        if args.command == "set-budget":
            found = await store.set_budget(args.name, args.budget_usd)
        else:
            found = await store.disable_key(args.name)
        print("Done." if found else f"There is no key named {args.name}.", file=sys.stderr)
        return 0 if found else 1
    finally:
        await store.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args, Settings().database_url.get_secret_value()))
    except StoreUnavailable as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
