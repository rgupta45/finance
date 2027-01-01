"""Source health state machine (LLD 7.2) and the healthchecks ping."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from finance.core.logging import configure_logging
from finance.ingest import health as h
from finance.ingest.base import HeartbeatRule
from finance.jobs.source_health import ping_healthchecks

# Tuesday 2026-12-29: regular session 14:30-21:00 UTC.
OPEN = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)
LONG_AGO = OPEN - timedelta(days=3)
RULE = HeartbeatRule(max_silence_s=600, window="regular")


def _state(**kw: Any) -> h.HealthState:
    return replace(h.HealthState.new("s", OPEN), **kw)


def test_quiet_overnight_isnt_silent_at_the_open() -> None:
    st = _state(last_item_at=OPEN - timedelta(hours=17))
    assert h.judge(st, RULE, OPEN + timedelta(minutes=1), LONG_AGO)[0] == "ok"
    status, reason = h.judge(st, RULE, OPEN + timedelta(minutes=11), LONG_AGO)
    assert status == "silent" and "limit 600s" in reason


def test_outside_the_window_nothing_is_silent() -> None:
    st = _state(last_item_at=LONG_AGO)
    assert h.judge(st, RULE, datetime(2026, 12, 29, 22, 0, tzinfo=UTC), LONG_AGO)[0] == "ok"
    assert h.judge(st, RULE, datetime(2027, 1, 2, 15, 0, tzinfo=UTC), LONG_AGO)[0] == "ok"


@pytest.mark.parametrize(
    ("window", "moment", "active"),
    [
        ("always", datetime(2027, 1, 2, 3, 0, tzinfo=UTC), True),
        ("weekdays", datetime(2026, 12, 25, 15, 0, tzinfo=UTC), True),  # holiday, still a weekday
        ("weekdays", datetime(2027, 1, 2, 15, 0, tzinfo=UTC), False),
        ("extended", datetime(2026, 12, 29, 10, 0, tzinfo=UTC), True),  # 05:00 New York
        ("extended", datetime(2026, 12, 29, 8, 0, tzinfo=UTC), False),
        ("regular", datetime(2026, 12, 29, 10, 0, tzinfo=UTC), False),
    ],
)
def test_windows(window: str, moment: datetime, active: bool) -> None:
    rule = HeartbeatRule(max_silence_s=60, window=window)  # type: ignore[arg-type]
    assert (h.window_open(rule, moment) is not None) is active


def test_a_source_that_never_reported_counts_from_process_start() -> None:
    st = _state()
    now = OPEN + timedelta(hours=1)
    assert h.judge(st, RULE, now, started_at=now - timedelta(minutes=5))[0] == "ok"
    assert h.judge(st, RULE, now, started_at=LONG_AGO)[0] == "silent"


def test_silent_then_an_item_makes_it_ok_at_once() -> None:
    st, change = h.evaluate(_state(), RULE, OPEN + timedelta(minutes=20), LONG_AGO)
    assert (
        st.status == "silent"
        and change is not None
        and (change.old, change.new)
        == (
            "ok",
            "silent",
        )
    )
    back = h.on_items(st, OPEN + timedelta(minutes=21), 1, [])
    assert back.status == "ok" and back.items_1h == 1
    assert back.status_since == OPEN + timedelta(minutes=21)


def test_errors_degrade_only_with_enough_attempts() -> None:
    now = OPEN + timedelta(minutes=5)
    st = _state(last_item_at=now)
    for _ in range(4):
        st = h.on_error(st, now, "boom")
    assert h.judge(st, RULE, now)[0] == "ok"  # 4 errors: too few attempts to judge
    st = h.on_error(st, now, "boom")
    assert h.judge(st, RULE, now)[0] == "degraded"
    st = h.on_items(st, now, 100, [])
    assert h.judge(st, RULE, now)[0] == "ok"  # 5 of 105 is under 20%


def test_lag_baseline_and_degraded_on_slow() -> None:
    st = _state(last_item_at=OPEN)
    st = h.on_items(st, OPEN + timedelta(minutes=1), 3, [100_000, 200_000, 300_000])
    assert st.p50_lag_ms == 200_000
    st = h.on_items(st, OPEN + timedelta(minutes=2), 8, [400_000] * 8)
    assert st.p50_lag_ms == round((200_000 * 3 + 400_000 * 8) / 11)  # count-weighted
    # The window closes with 11 samples: its median becomes the baseline.
    st = h.on_items(st, OPEN + timedelta(minutes=61), 1, [700_000])
    assert (st.lag_baseline_ms, st.p50_lag_ms, st.items_1h) == (345_455, 700_000, 1)
    assert h.judge(st, RULE, OPEN + timedelta(minutes=61))[0] == "ok"  # < 3 x baseline
    st = h.on_items(st, OPEN + timedelta(minutes=62), 1, [3_000_000])
    assert h.judge(st, RULE, OPEN + timedelta(minutes=62))[0] == "degraded"
    # A source whose lag is the provider's own delay never goes degraded on lag (D-145).
    no_lag_alarm = RULE.model_copy(update={"lag_alarm": False})
    assert h.judge(st, no_lag_alarm, OPEN + timedelta(minutes=62))[0] == "ok"


def test_the_first_baseline_needs_enough_samples() -> None:
    # D-148 review: one late item in the first window after a reset must not set it.
    st = _state(last_item_at=OPEN)
    st = h.on_items(st, OPEN + timedelta(minutes=1), 1, [3_600_000])
    st = h.on_items(st, OPEN + timedelta(minutes=61), 1, [])
    assert st.lag_baseline_ms is None


def test_a_baseline_counts_as_at_least_a_minute() -> None:
    # A 0 ms baseline would disable the alarm and never rise; seconds mustn't alarm.
    st = _state(last_item_at=OPEN, lag_baseline_ms=0)
    st = h.on_items(st, OPEN + timedelta(minutes=1), 1, [150_000])
    assert h.judge(st, RULE, OPEN + timedelta(minutes=1))[0] == "ok"  # 2.5 min < 3 min
    st = h.on_items(st, OPEN + timedelta(minutes=2), 1, [600_000])
    assert h.judge(st, RULE, OPEN + timedelta(minutes=2))[0] == "degraded"
    st = h.on_items(st, OPEN + timedelta(minutes=61), 1, [])
    assert st.lag_baseline_ms == round(0.2 * 180_000)  # rises from 0


def test_one_bad_window_moves_the_baseline_at_most_to_the_alarm_level() -> None:
    # 1a.1e soak (D-148): one window of hours-old re-reads lifted a 3-minute baseline to
    # 1.5 hours. Now a window counts for at most 3x the baseline.
    st = _state(last_item_at=OPEN, lag_baseline_ms=180_000)
    st = h.on_items(st, OPEN + timedelta(minutes=1), 5, [30_000_000] * 5)
    st = h.on_items(st, OPEN + timedelta(minutes=61), 1, [])
    assert st.lag_baseline_ms == round(0.2 * 540_000 + 0.8 * 180_000)  # 252 000
    # A lasting slowdown still lifts it, window by window.
    for hour in range(2, 12):
        now = OPEN + timedelta(minutes=60 * hour + 1)
        st = h.on_items(st, now, 5, [1_000_000] * 5)
    assert 800_000 < (st.lag_baseline_ms or 0) <= 1_000_000


def test_finnhub_news_has_no_lag_alarm() -> None:
    from finance.ingest.sources import SOURCE_RULES

    assert SOURCE_RULES["finnhub_news"].lag_alarm is False
    assert SOURCE_RULES["alpaca_news"].lag_alarm is True


def test_error_text_is_redacted_and_truncated() -> None:
    st = h.on_error(_state(), OPEN, "GET https://api.x/q?apikey=SECRET123 failed " + "x" * 900)
    assert st.last_error is not None
    assert "SECRET123" not in st.last_error
    assert len(st.last_error) == h.ERROR_TEXT_MAX


def test_register_source_rejects_conflicts() -> None:
    h.register_source("unit-test-src", RULE)
    h.register_source("unit-test-src", RULE)
    with pytest.raises(ValueError, match="different rules"):
        h.register_source("unit-test-src", HeartbeatRule(max_silence_s=5))


async def test_ping_ok_and_fail() -> None:
    seen: list[tuple[str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.content))
        return httpx.Response(200)

    t = httpx.MockTransport(handler)
    assert await ping_healthchecks("https://hc.example/abc", [], t)
    assert await ping_healthchecks("https://hc.example/abc", ["alpaca", "edgar"], t)
    assert seen == [
        ("https://hc.example/abc", b"all sources ok"),
        ("https://hc.example/abc/fail", b"silent: alpaca, edgar"),
    ]


async def test_ping_failure_is_logged_without_the_url(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", json_output=False)  # what the worker runs with
    t = httpx.MockTransport(lambda r: httpx.Response(500))
    assert not await ping_healthchecks("https://hc.example/secret-uuid", [], t)
    out = capsys.readouterr().out
    assert "secret-uuid" not in out
    assert "HTTPStatusError" in out


def test_silent_stays_silent_after_the_window_closes() -> None:
    st, _ = h.evaluate(_state(last_item_at=OPEN), RULE, OPEN + timedelta(hours=2), LONG_AGO)
    assert st.status == "silent"
    after_close = datetime(2026, 12, 29, 22, 0, tzinfo=UTC)
    st, change = h.evaluate(st, RULE, after_close, LONG_AGO)
    assert st.status == "silent" and change is None
    # Never-silent sources are still ok outside the window.
    assert h.judge(_state(last_item_at=LONG_AGO), RULE, after_close, LONG_AGO)[0] == "ok"


def test_error_rate_counts_attempts_not_just_errors() -> None:
    now = OPEN + timedelta(minutes=5)
    st = h.on_items(_state(last_item_at=now), now, 1, [])
    for _ in range(4):
        st = h.on_error(st, now, "boom")
    assert h.judge(st, RULE, now)[0] == "degraded"  # 4 errors in 5 attempts


def test_items_without_lag_dont_dilute_the_median() -> None:
    st = h.on_items(_state(), OPEN, 100, [1000])
    st = h.on_items(st, OPEN + timedelta(minutes=1), 10, [9000] * 10)
    assert st.lag_samples_1h == 11
    assert st.p50_lag_ms == round((1000 * 1 + 9000 * 10) / 11)


def test_empty_sources_url_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from finance.core.config import AppConfig

    monkeypatch.setenv("HEALTHCHECKS_SOURCES_URL", "")
    assert AppConfig(_env_file=None).healthchecks_sources_url is None  # type: ignore[call-arg]
