"""LLD test 20: the redaction filter masks tokens, phones, emails, URLs and numbers."""

import io
import json
import logging
from uuid import UUID

import pytest

from finance.core.logging import (
    JsonFormatter,
    RedactionFilter,
    correlation_id,
    redact,
    user_ref,
)


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
        ('{"authorization": "Basic dXNlcjpwYXNz"}', "dXNlcjpwYXNz"),
        ("called with bearer sk-ant-api03-XYZ", "sk-ant-api03-XYZ"),
        ("api_key=FAKE0000EXAMPLE", "FAKE0000EXAMPLE"),  # gitleaks:allow - fake test value
        ("password: hunter2!", "hunter2!"),
        ("postgresql://app_rw:s3cr3t@db:5432/finance", "s3cr3t"),
        ("mail someone@example.com now", "someone@example.com"),
        ("call +1 415 555 0100", "415 555 0100"),
        ("whatsapp from +14155550100", "14155550100"),
        ("call +1 (415) 555-0100", "555-0100"),
        ("call (415) 555-0100", "555-0100"),
        ("call 415.555.0100", "555.0100"),
        ("india +91 98765 43210", "98765 43210"),
        ("ssn 123-45-6789", "123-45-6789"),
        ("card 4111 1111 1111 1111", "4111 1111 1111 1111"),
        ("account 000123456789", "000123456789"),
        ("access https://bridge.simplefin.org/simplefin/claim/XYZ", "claim/XYZ"),
    ],
)
def test_redaction_filter_masks_tokens_phones_emails_urls(raw: str, secret: str) -> None:
    out = redact(raw)
    assert secret not in out
    assert "[REDACTED]" in out


@pytest.mark.parametrize(
    "safe",
    ["NVDA fell 4.2% at 10:31", "event 2026-12-22 severity 5", "qty 150 price 182.35"],
)
def test_redaction_leaves_ordinary_text_alone(safe: str) -> None:
    assert redact(safe) == safe


def _capture() -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("finance.alerts.test")
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    return logger, stream


def test_args_and_exceptions_are_redacted_too() -> None:
    logger, stream = _capture()
    logger.info("user %s phone %s", "a@b.co", "+919876543210")
    try:
        raise RuntimeError("token=abcdef123")
    except RuntimeError:
        logger.exception("failed")
    text = stream.getvalue()
    for secret in ("a@b.co", "+919876543210", "abcdef123"):
        assert secret not in text


def test_json_lines_carry_correlation_id_and_component() -> None:
    logger, stream = _capture()
    token = correlation_id.set("req-12345678")
    try:
        logger.info("hello")
    finally:
        correlation_id.reset(token)
    line = json.loads(stream.getvalue())
    assert line["correlation_id"] == "req-12345678"
    assert line["component"] == "alerts"
    assert line["msg"] == "hello"


def test_user_ref_is_stable_and_not_the_id() -> None:
    uid = UUID("12345678-1234-5678-1234-567812345678")
    assert user_ref(uid) == user_ref(uid)
    assert str(uid) not in user_ref(uid)
    assert len(user_ref(uid)) == 12
