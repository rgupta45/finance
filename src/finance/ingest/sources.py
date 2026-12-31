"""Every source's heartbeat rule, in one place (LLD 7.2).

The worker judges source health, but only the stream and poll processes load the adapters.
So the rules live here, imported by both: a source that never starts is still judged,
and flagged silent, instead of being forgotten. Each adapter PR adds its entry and the
adapter refers to it (`expected_heartbeat = SOURCE_RULES["alpaca_news"]`).

"Silent" means the feed is broken, not that the news is quiet: pollers and streams report
a sign of life (`health.record_alive`) after every successful call, items or not.
"""

from finance.ingest.base import HeartbeatRule

SOURCE_RULES: dict[str, HeartbeatRule] = {
    # Alpaca news, polled every minute for the whole watch list, around the clock
    # (news breaks at weekends too). Ten missed polls in a row is an outage (D-142).
    "alpaca_news": HeartbeatRule(max_silence_s=600, window="always"),
    # The live news socket for the top stocks. It reports life every couple of minutes
    # while connected; judged only on trading days, 04:00-20:00 New York (D-142).
    "alpaca_news_stream": HeartbeatRule(max_silence_s=300, window="extended"),
    # Daily bars, fetched after each close. 100 hours covers a long weekend
    # (Thursday close to Monday close over Good Friday) without a false alarm (D-142).
    "alpaca_bars_daily": HeartbeatRule(max_silence_s=100 * 3600, window="always"),
}

# Company master (1a.1b): the SEC ticker list, refreshed daily.
SOURCE_RULES["sec_tickers"] = HeartbeatRule(max_silence_s=26 * 3600, window="always")

# SEC filings and trading halts (1a.1d, D-143). Both report life after every successful
# poll, so silence means a broken feed. EDGAR is polled every minute 06:00-22:00 New York
# on weekdays and every 10 minutes otherwise: 30 minutes is three missed off-hours polls.
SOURCE_RULES["sec_edgar"] = HeartbeatRule(max_silence_s=1800, window="always")
# Halts are polled every minute from 04:00 to 20:00 on trading days: ten missed polls
# while markets trade is an outage. Off-hours polls are extra coverage, not judged.
SOURCE_RULES["nasdaq_halts"] = HeartbeatRule(max_silence_s=600, window="extended")

# Finnhub and the press wires (1a.1d-2, D-144). Polls report life after every successful
# read, so "silent" means the reads keep failing, not that there was no news.
# Finnhub company news, every minute around the clock: ten failed polls in a row.
# Its items routinely arrive hours after publication (Finnhub's own delay, which swings
# from hour to hour), so a slow hour says nothing about our feed: no lag alarm (D-145).
SOURCE_RULES["finnhub_news"] = HeartbeatRule(max_silence_s=600, window="always", lag_alarm=False)
# The earnings calendar, read every 15 minutes: eight failed reads, two hours.
SOURCE_RULES["finnhub_earnings"] = HeartbeatRule(max_silence_s=2 * 3600, window="always")
# Press wires, read every minute. Judged on weekdays only (releases are a weekday
# business); 30 minutes of failed reads is an outage, shorter blips are not.
for _wire in ("press_globenewswire", "press_prnewswire", "press_businesswire"):
    SOURCE_RULES[_wire] = HeartbeatRule(max_silence_s=1800, window="weekdays")

# Sources whose every item is its own record (D-145): two filings or two halts are never
# one story, however alike their text ("BofA Finance LLC filed 424B2" many times a day).
# Their items still join clusters started by other sources, and vice versa.
DISTINCT_ITEM_SOURCES: frozenset[str] = frozenset({"sec_edgar", "nasdaq_halts"})
