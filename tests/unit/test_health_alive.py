"""A successful call with nothing new is a sign of life (D-142)."""

from datetime import UTC, datetime, timedelta

from finance.ingest import health as h
from finance.ingest.base import HeartbeatRule
from finance.ingest.sources import SOURCE_RULES

OPEN = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)


def test_alive_clears_silence_and_counts_as_one_success() -> None:
    rule = HeartbeatRule(max_silence_s=600, window="always")
    st, _ = h.evaluate(h.HealthState.new("s", OPEN), rule, OPEN + timedelta(hours=1), OPEN)
    assert st.status == "silent"
    back = h.on_alive(st, OPEN + timedelta(hours=1, minutes=1))
    assert back.status == "ok" and back.items_1h == 1 and back.p50_lag_ms is None
    assert h.judge(back, rule, OPEN + timedelta(hours=1, minutes=5), OPEN)[0] == "ok"


def test_alpaca_rules_are_registered_for_every_process() -> None:
    assert {"alpaca_news", "alpaca_news_stream", "alpaca_bars_daily"} <= set(SOURCE_RULES)
    assert {"alpaca_news", "alpaca_news_stream", "alpaca_bars_daily"} <= set(h.registered())
    # 100 hours: Thursday's close to Monday's over Good Friday is 96 hours.
    assert SOURCE_RULES["alpaca_bars_daily"].max_silence_s >= 96 * 3600


def test_quiet_polls_count_in_the_error_rate() -> None:
    """55 empty successful polls and 5 timeouts in an hour is healthy, not 100% errors."""
    rule = HeartbeatRule(max_silence_s=600, window="always")
    st = h.HealthState.new("s", OPEN)
    for i in range(60):
        now = OPEN + timedelta(seconds=55 * i)
        st = h.on_error(st, now, "timeout") if i % 12 == 0 else h.on_alive(st, now)
    assert (st.items_1h, st.errors_1h) == (55, 5)
    assert h.judge(st, rule, OPEN + timedelta(minutes=55), OPEN)[0] == "ok"
