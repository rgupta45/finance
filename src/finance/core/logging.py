"""JSON logging with correlation ids and redaction (LLD 3.8).

`RedactionFilter` masks secrets and personal data in every log record before any handler
writes it: bearer tokens, credentials in URLs, emails, phone numbers, SSNs, long digit runs
(account and card numbers) and SimpleFIN access URLs. It's a safety net: code should still
never log these values on purpose.
"""

import hashlib
import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
current_user_ref: ContextVar[str | None] = ContextVar("current_user_ref", default=None)

MASK = "[REDACTED]"

# Order matters: whole-token patterns run before the generic digit and email rules.
# Values already masked ([REDACTED]) are skipped, so redacted text isn't flagged again.
# (kind, pattern, replacement). `kind` names what was found, for the LLM PII guard.
_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    # SimpleFIN access URLs carry credentials: drop the whole URL.
    (
        "simplefin_url",
        re.compile(r"https?://[^\s/]*simplefin[^\s]*", re.IGNORECASE),
        f"{MASK}:simplefin-url",
    ),
    # Credentials embedded in any URL: scheme://user:pass@host
    (
        "url_credentials",
        re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", re.IGNORECASE),
        rf"\g<scheme>{MASK}@",
    ),
    # Authorization headers and bearer tokens.
    (
        "authorization",
        re.compile(
            r"(?P<k>authorization[\"']?\s*[:=]\s*[\"']?)(?:bearer\s+|basic\s+)?(?!\[REDACTED\])[^\s\"',}]+",
            re.IGNORECASE,
        ),
        rf"\g<k>{MASK}",
    ),
    ("bearer", re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), f"Bearer {MASK}"),
    (
        "secret_assignment",
        re.compile(
            r"(?P<k>\b(?:api[_-]?key|token|secret|password|passwd|pwd)[\"']?\s*[:=]\s*[\"']?)"
            r"(?!\[REDACTED\])[^\s\"',}]+",
            re.IGNORECASE,
        ),
        rf"\g<k>{MASK}",
    ),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), f"{MASK}:email"),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), f"{MASK}:ssn"),
    # Phone numbers: E.164 (+ then 8-15 digits) and national forms such as (415) 555-0100,
    # with spaces, dashes, dots or parentheses between digit groups.
    ("phone", re.compile(r"\+\d(?:[\s.()-]{0,2}\d){7,14}\b"), f"{MASK}:phone"),
    ("phone", re.compile(r"\(\d{3}\)\s?\d{3}[\s.-]?\d{4}\b"), f"{MASK}:phone"),
    ("phone", re.compile(r"\b\d{3}[.-]\d{3}[.-]\d{4}\b"), f"{MASK}:phone"),
    # 9+ digits, allowing spaces or dashes between groups (cards, accounts, routing numbers).
    ("long_number", re.compile(r"\b\d(?:[ -]?\d){8,}\b"), f"{MASK}:number"),
]


def redact(text: str) -> str:
    """Return `text` with every sensitive pattern masked."""
    for _kind, pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def find_sensitive(text: str) -> set[str]:
    """Return the kinds of sensitive data present in `text` (empty set if none).

    Same patterns as `redact`, so logs and the LLM gateway agree on what counts as sensitive.
    """
    return {kind for kind, pattern, _ in _PATTERNS if pattern.search(text)}


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_redact_value(v) for v in value)
    return value


class RedactionFilter(logging.Filter):
    """Masks sensitive data in the message, its arguments, any exception text and extras."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        extra = getattr(record, "extra", None)
        if isinstance(extra, dict):
            record.extra = _redact_value(extra)
        return True


def user_ref(user_id: UUID) -> str:
    """A short, stable, non-reversible reference to a user for logs."""
    return hashlib.sha256(b"user-ref:" + user_id.bytes).hexdigest()[:12]


class JsonFormatter(logging.Formatter):
    """One JSON object per line with the LLD fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "correlation_id": correlation_id.get(),
            "user_ref": current_user_ref.get(),
            "component": record.name.split(".")[1] if record.name.startswith("finance.") else None,
        }
        extra = getattr(record, "extra", None)
        if isinstance(extra, dict):
            payload["extra"] = extra
        if record.exc_text:
            payload["exc"] = record.exc_text
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Install one stdout handler with redaction on the root logger. Safe to call twice."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(
        JsonFormatter() if json_output else logging.Formatter("%(levelname)s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # HTTP clients log each request's full URL at INFO; URLs can carry secrets (API keys,
    # healthchecks ids), so only their warnings get through.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # Uvicorn installs its own handlers; route them through ours so they're redacted too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
