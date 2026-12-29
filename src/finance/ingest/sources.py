"""Every source's heartbeat rule, in one place (LLD 7.2).

The worker judges source health, but only the stream and poll processes load the adapters.
So the rules live here, imported by both: a source that never starts is still judged,
and flagged silent, instead of being forgotten. Each adapter PR adds its entry and the
adapter refers to it (`expected_heartbeat = SOURCE_RULES["alpaca_news"]`).
"""

from finance.ingest.base import HeartbeatRule

SOURCE_RULES: dict[str, HeartbeatRule] = {}
