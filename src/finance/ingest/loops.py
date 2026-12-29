"""Helpers for the long-running ingest loops in the `stream` process (D-142, D-144).

`run_every` runs one poll on a fixed beat and books each failure against the source's
health; `report` writes health without ever raising (the database may be briefly down).
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import shared_session
from finance.ingest import health

log = logging.getLogger(__name__)


class SourceError(Exception):
    """A source call failed in an expected way (HTTP error, rate limit, bad payload).

    Its message is safe to log and store: subclasses never put keys or URLs with keys in it.
    """


async def report(engine: AsyncEngine, fn: Callable[..., Awaitable[None]], *args: Any) -> None:
    """A source-health write that never raises."""
    try:
        async with shared_session(engine) as s:
            await fn(s, *args)
    except Exception:
        log.exception("could not record source health")


async def wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def run_every(
    engine: AsyncEngine,
    seconds: float,
    fn: Callable[[], Awaitable[Any]],
    health_source: str,
    stop: asyncio.Event,
    expected: tuple[type[BaseException], ...] = (SourceError,),
) -> None:
    """Run `fn` every `seconds` until `stop`; failures go to the source's health.

    `expected` errors are logged with their (key-free) message; anything else with its type
    only, as an unexpected exception's text could carry request details.
    """
    while not stop.is_set():
        started = time.monotonic()
        try:
            await fn()
        except expected as exc:
            log.warning("%s failed: %s", health_source, exc)
            await report(engine, health.record_error, health_source, str(exc))
        except Exception as exc:
            log.exception("%s failed", health_source)
            await report(engine, health.record_error, health_source, type(exc).__name__)
        await wait_or_stop(stop, max(1.0, seconds - (time.monotonic() - started)))
