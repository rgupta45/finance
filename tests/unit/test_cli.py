"""Command-line parsing (the commands themselves are tested against Postgres)."""

from uuid import uuid4

import pytest

from finance.cli.__main__ import build_parser, main


def test_watch_needs_a_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINANCE_USER", raising=False)
    with pytest.raises(SystemExit):
        build_parser().parse_args(["watch", "list"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["watch", "list", "--user", "not-a-uuid"])


def test_user_defaults_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    uid = uuid4()
    monkeypatch.setenv("FINANCE_USER", str(uid))
    args = build_parser().parse_args(["watch", "add", "aapl", "brk-b", "--exchange", "XNAS"])
    assert (args.user, args.tickers, args.exchange) == (uid, ["aapl", "brk-b"], "XNAS")


def test_user_add_has_no_personal_data_flags() -> None:
    args = build_parser().parse_args(["user", "add", "--role", "admin"])
    assert args.role == "admin" and not hasattr(args, "email") and not hasattr(args, "name")


def test_user_add_refuses_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit, match="interactive"):
        main(["user", "add"])
