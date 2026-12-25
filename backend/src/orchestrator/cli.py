"""Operator commands:  python -m orchestrator.cli --help

In Docker:  docker compose run --rm migrate python -m orchestrator.cli usage
"""

import argparse
import asyncio
import getpass
import logging
import sys
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from orchestrator.auth import Accounts, AuthError, EmailTakenError
from orchestrator.config import get_settings
from orchestrator.logs import setup_logging
from orchestrator.migrate import migrate
from orchestrator.store.models import MonthlyUsage, User
from orchestrator.usage import MICROS, month_of

MIN_PASSWORD = 10


class _NoLimit:
    async def hit(self, key: str, limit: int, window_s: int) -> None:
        return None


def _read_password() -> str:
    password = getpass.getpass("Password: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"the password needs at least {MIN_PASSWORD} characters")
    return password


async def _print_usage(engine: AsyncEngine) -> None:
    month = month_of(datetime.now(UTC))
    spent = func.coalesce(func.sum(MonthlyUsage.cost_micros), 0)
    stmt = (
        select(User.email, User.disabled, User.budget_micros, spent)
        .outerjoin(MonthlyUsage, (MonthlyUsage.user_id == User.id) & (MonthlyUsage.month == month))
        .group_by(User.id)
        .order_by(spent.desc())
    )
    default = get_settings().user_monthly_budget_usd
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    print(f"{month}: ${sum(int(r[3]) for r in rows) / MICROS:.2f} in total")
    for email, disabled, budget, micros in rows:
        limit = default if budget is None else budget / MICROS
        print(f"  {email}: ${int(micros) / MICROS:.4f} of ${limit:.2f}{' (disabled)' * disabled}")


async def run(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    accounts = Accounts(engine, _NoLimit(), settings.session_days)
    try:
        match args.command:
            case "migrate":
                logging.getLogger("alembic.runtime.migration").setLevel(logging.INFO)
                await migrate(engine, settings.database_url)
                print("Database is up to date.")
            case "create-user":
                await accounts.create(args.email, _read_password())
            case "reset-password":
                await accounts.set_password(args.email, _read_password())
            case "disable-user" | "enable-user":
                await accounts.set_disabled(args.email, args.command == "disable-user")
            case "set-budget":
                usd = None if args.usd == "default" else float(args.usd)
                await accounts.set_budget(args.email, None if usd is None else round(usd * MICROS))
            case "adopt-tasks":
                print(f"{await accounts.adopt_tasks(args.email)} tasks assigned.")
            case "usage":
                await _print_usage(engine)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="upgrade the database")
    sub.add_parser("usage", help="this month's cost per user")
    for name, text in (
        ("create-user", "add an account (asks for the password)"),
        ("reset-password", "set a new password and sign the user out everywhere"),
        ("disable-user", "block an account"),
        ("enable-user", "unblock an account"),
        ("adopt-tasks", "give a user the tasks from before accounts existed"),
        ("set-budget", "monthly budget in USD for one user, or 'default'"),
    ):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("email")
        if name == "set-budget":
            cmd.add_argument("usd")
    setup_logging(as_json=False)
    try:
        asyncio.run(run(parser.parse_args()))
    except EmailTakenError:
        sys.exit("error: that email already has an account")
    except AuthError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
