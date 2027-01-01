"""`python -m finance.cli`: users, watch lists and company-master refreshes.

  user add [--role admin|member] [--no-email]   (name and email are asked for, so they
                                                 stay out of shell history)
  watch add|remove --user ID TICKER... [--exchange MIC]   (an unknown ticker is looked up
                                                 as an ETF: SEC fund list + OpenFIGI, D-147)
  watch list --user ID
  refresh sec | refresh openfigi
  stats sources [--days N]                      (which source reports stories first)

--user defaults to the FINANCE_USER environment variable.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from finance.cli import users, watch
from finance.core.config import get_config
from finance.core.db import shared_session
from finance.core.errors import ConfigError
from finance.core.logging import configure_logging
from finance.ingest import funds, stats
from finance.ingest.adapters.openfigi import OpenFigiClient
from finance.ingest.adapters.sec_tickers import SecClient


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise argparse.ArgumentTypeError("not a user id (UUID)") from None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m finance.cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="group", required=True)

    user = sub.add_parser("user").add_subparsers(dest="action", required=True)
    ua = user.add_parser("add", help="create a user (asks for name and email)")
    ua.add_argument("--role", choices=["admin", "member"], default="member")
    ua.add_argument("--no-email", action="store_true", help="don't ask for an email")

    w = sub.add_parser("watch").add_subparsers(dest="action", required=True)
    default_user = os.environ.get("FINANCE_USER")
    for name in ("add", "remove", "list"):
        cmd = w.add_parser(name)
        cmd.add_argument(
            "--user",
            type=_uuid,
            default=_uuid(default_user) if default_user else None,
            required=default_user is None,
            help="user id (or FINANCE_USER)",
        )
        if name != "list":
            cmd.add_argument("tickers", nargs="+", metavar="TICKER")
            cmd.add_argument("--exchange", help="MIC, e.g. XNAS, when a ticker is ambiguous")

    r = sub.add_parser("refresh").add_subparsers(dest="action", required=True)
    r.add_parser("sec", help="refresh companies and listings from the SEC ticker list")
    r.add_parser("openfigi", help="map watched companies to FIGIs")

    st = sub.add_parser("stats").add_subparsers(dest="action", required=True)
    ss = st.add_parser("sources", help="first-reporter statistics per source (D-144)")
    ss.add_argument("--days", type=int, default=30, help="stories first seen in the last N days")
    return p


def _secret(value: object) -> str | None:
    getter = getattr(value, "get_secret_value", None)
    return getter() if callable(getter) else None


def fund_finder() -> funds.FundFinder:
    """The ETF lookup, built on first use, so a missing key only matters when it's needed."""
    real: funds.FundFinder | None = None

    async def find(ticker: str) -> funds.FundInfo:
        nonlocal real
        if real is None:
            cfg = get_config()
            real = funds.finder(
                SecClient(_secret(cfg.sec_contact_email)), OpenFigiClient(_secret(cfg.openfigi_key))
            )
        return await real(ticker)

    return find


def _ask(prompt: str, *, required: bool) -> str | None:
    if not sys.stdin.isatty():
        raise SystemExit("error: user add needs an interactive terminal")
    value = input(prompt).strip()
    if required and not value:
        raise SystemExit("error: a value is required")
    return value or None


async def run(args: argparse.Namespace) -> int:
    if args.group == "user":
        name = _ask("Display name: ", required=True)
        email = None if args.no_email else _ask("Email (blank for none): ", required=False)
        uid = await users.add_user(name or "", email, args.role)
        print(f"created user {uid}")
        print(f"tip: export FINANCE_USER={uid}")
        return 0
    if args.group == "watch":
        if args.action == "list":
            rows = await watch.listing(args.user)
            for row in rows:
                note = "  (listing closed: remove and re-add)" if row.closed else ""
                print(f"{row.ticker:<8} {row.exchange:<5} {row.company}{note}")
            print(f"{len(rows)} watched")
        elif args.action == "add":
            new_funds = await watch.add_funds(args.tickers, args.exchange, fund_finder())
            if new_funds:
                print(f"new ETFs in the company list: {', '.join(new_funds)}")
            n = await watch.add(args.user, args.tickers, args.exchange)
            print(f"added {n} (of {len(args.tickers)})")
        else:
            n = await watch.remove(args.user, args.tickers, args.exchange)
            print(f"removed {n}")
        return 0
    if args.group == "stats":
        return await _stats(args.days)
    from finance.jobs import company_master  # needs the queue app; import only when used

    counts = await (
        company_master.run_sec_refresh() if args.action == "sec" else company_master.run_figi_fill()
    )
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


async def _stats(days: int) -> int:
    if days <= 0:
        raise ValueError("--days must be positive")
    until = datetime.now(UTC)
    async with shared_session() as session:
        rows = await stats.first_reporter(session, until - timedelta(days=days), until)
    for line in stats.format_table(rows):
        print(line)
    if not rows:
        print(f"no stories in the last {days} days")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = get_config()
    configure_logging(config.log_level, json_output=False)
    try:
        return asyncio.run(run(args))
    except (users.UserExistsError, watch.WatchError, ConfigError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
