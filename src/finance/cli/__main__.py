"""`python -m finance.cli`: users, watch lists and company-master refreshes.

  user add [--role admin|member] [--no-email]   (name and email are asked for, so they
                                                 stay out of shell history)
  watch add|remove --user ID TICKER... [--exchange MIC]
  watch list --user ID
  refresh sec | refresh openfigi

--user defaults to the FINANCE_USER environment variable.
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from uuid import UUID

from finance.cli import users, watch
from finance.core.config import get_config
from finance.core.errors import ConfigError
from finance.core.logging import configure_logging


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
    return p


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
            n = await watch.add(args.user, args.tickers, args.exchange)
            print(f"added {n} (of {len(args.tickers)})")
        else:
            n = await watch.remove(args.user, args.tickers, args.exchange)
            print(f"removed {n}")
        return 0
    from finance.jobs import company_master  # needs the queue app; import only when used

    counts = await (
        company_master.run_sec_refresh() if args.action == "sec" else company_master.run_figi_fill()
    )
    print(" ".join(f"{k}={v}" for k, v in counts.items()))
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
