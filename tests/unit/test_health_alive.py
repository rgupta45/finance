"""A successful call with nothing new is a sign of life (D-142)."""

from datetime import UTC, datetime, timedelta

from finance.ingest import health as h
from finance.ingest.base import HeartbeatRule
from finance.ingest.sources import SOURCE_RULES

OPEN = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)


def test_alive_clears_silence_without_counting_items() -> None:
    rule = HeartbeatRule(max_silence_s=600, window="always")
    st, _ = h.evaluate(h.HealthState.new("s", OPEN), rule, OPEN + timedelta(hours=1), OPEN)
    assert st.status == "silent"
    back = h.on_alive(st, OPEN + timedelta(hours=1, minutes=1))
    assert back.status == "ok" and back.items_1h == 0 and back.p50_lag_ms is None
    assert h.judge(back, rule, OPEN + timedelta(hours=1, minutes=5), OPEN)[0] == "ok"


def test_alpaca_rules_are_registered_for_every_process() -> None:
    assert {"alpaca_news", "alpaca_news_stream", "alpaca_bars_daily"} <= set(SOURCE_RULES)
    assert {"alpaca_news", "alpaca_news_stream", "alpaca_bars_daily"} <= set(h.registered())
    # 100 hours: Thursday's close to Monday's over Good Friday is 96 hours.
    assert SOURCE_RULES["alpaca_bars_daily"].max_silence_s >= 96 * 3600
