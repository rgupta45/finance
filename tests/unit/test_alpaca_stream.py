"""The Alpaca news socket against a scripted fake: auth, subscribe, resubscribe, reconnect."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from pydantic import SecretStr

from finance.ingest.adapters.alpaca import Credentials
from finance.ingest.adapters.alpaca_news import (
    Backoff,
    NewsStream,
    StreamError,
    subscription_diff,
)

CREDS = Credentials(SecretStr("fake-key-id"), SecretStr("fake-secret-value"))
CONNECTED = [{"T": "success", "msg": "connected"}]
AUTHED = [{"T": "success", "msg": "authenticated"}]
NEWS = [{"T": "n", "id": 7, "headline": "Acme news", "symbols": ["ACMR"]}]


class FakeSocket:
    """Replays `script`: lists are sent as JSON frames, exceptions are raised by recv."""

    def __init__(self, script: list[Any]) -> None:
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        for step in script:
            self.incoming.put_nowait(step)
        self.sent: list[dict[str, Any]] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        step = await self.incoming.get()  # blocks when the script is exhausted
        if isinstance(step, BaseException):
            raise step
        return json.dumps(step)


class Harness:
    def __init__(self, sockets: list[FakeSocket], symbols: Callable[[int], list[str]]) -> None:
        self.sockets = sockets
        self.stop = asyncio.Event()
        self.items: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.alive = 0
        self.delays: list[float] = []
        self.symbol_calls = 0
        self._symbols = symbols

        @asynccontextmanager
        async def connect(url: str) -> AsyncIterator[FakeSocket]:
            if not self.sockets:
                self.stop.set()
                raise OSError("no more sockets")
            yield self.sockets.pop(0)

        async def get_symbols() -> list[str]:
            self.symbol_calls += 1
            return self._symbols(self.symbol_calls)

        async def on_items(items: list[dict[str, Any]]) -> None:
            self.items.extend(items)

        async def on_alive() -> None:
            self.alive += 1

        async def on_error(msg: str) -> None:
            self.errors.append(msg)

        async def sleep(seconds: float) -> None:
            self.delays.append(seconds)

        self.stream = NewsStream(
            creds=CREDS,
            symbols=get_symbols,
            on_items=on_items,
            on_alive=on_alive,
            on_error=on_error,
            connect=connect,
            refresh_s=0.0,  # re-check symbols on every loop
            tick_s=0.01,
            backoff=Backoff(rand=lambda: 0.0),
            sleep=sleep,
        )

    async def run(self, until: Callable[["Harness"], bool]) -> None:
        async def watch() -> None:
            while not until(self):
                await asyncio.sleep(0.005)
            self.stop.set()

        await asyncio.wait_for(asyncio.gather(self.stream.run(self.stop), watch()), timeout=5)


async def test_authenticates_subscribes_and_delivers_news() -> None:
    sock = FakeSocket([CONNECTED, AUTHED, NEWS])
    h = Harness([sock], lambda n: ["ACMR", "WDGT"])
    await h.run(lambda h: bool(h.items))
    assert sock.sent[0] == {"action": "auth", "key": "fake-key-id", "secret": "fake-secret-value"}
    assert sock.sent[1] == {"action": "subscribe", "news": ["ACMR", "WDGT"]}
    assert [i["id"] for i in h.items] == [7]
    assert h.alive >= 1 and h.errors == []


async def test_follows_watch_list_changes() -> None:
    sock = FakeSocket([CONNECTED, AUTHED])
    lists = {1: ["A", "B"], 2: ["B", "C"]}
    h = Harness([sock], lambda n: lists.get(n, ["B", "C"]))
    await h.run(lambda h: h.symbol_calls >= 3)
    assert sock.sent[1:] == [
        {"action": "subscribe", "news": ["A", "B"]},
        {"action": "subscribe", "news": ["C"]},
        {"action": "unsubscribe", "news": ["A"]},
    ]


async def test_reconnects_with_backoff_and_waits_out_the_connection_limit() -> None:
    dropped = FakeSocket([CONNECTED, AUTHED, ConnectionResetError()])
    limit_error = [{"T": "error", "code": 406, "msg": "connection limit exceeded"}]
    limited = FakeSocket([CONNECTED, limit_error])
    good = FakeSocket([CONNECTED, AUTHED, NEWS])
    h = Harness([dropped, limited, good], lambda n: ["ACMR"])
    await h.run(lambda h: bool(h.items))
    assert h.delays == [1.0, 60.0]
    assert h.errors == ["ConnectionResetError", "406 connection limit exceeded"]
    # Each new connection subscribes again.
    assert {"action": "subscribe", "news": ["ACMR"]} in good.sent


async def test_bad_keys_wait_five_minutes() -> None:
    rejected = FakeSocket([CONNECTED, [{"T": "error", "code": 402, "msg": "auth failed"}]])
    h = Harness([rejected], lambda n: ["ACMR"])
    await h.run(lambda h: bool(h.delays))
    assert h.delays[0] == 300.0
    assert h.errors[0] == "402 auth failed"  # later entries: the harness ran out of sockets


async def test_symbol_limit_keeps_the_connection() -> None:
    sock = FakeSocket(
        [CONNECTED, AUTHED, [{"T": "error", "code": 405, "msg": "symbol limit exceeded"}], NEWS]
    )
    h = Harness([sock], lambda n: ["ACMR"])
    await h.run(lambda h: bool(h.items))
    assert h.errors == ["405 symbol limit exceeded"]
    assert h.delays == []


def test_backoff_grows_caps_and_resets() -> None:
    b = Backoff(rand=lambda: 0.0)
    assert [b.next_delay(OSError()) for _ in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    b.reset()
    assert b.next_delay(OSError()) == 1
    assert Backoff(rand=lambda: 1.0).next_delay(OSError()) == 1.25  # jitter up to +25%
    assert b.next_delay(StreamError(406, "limit")) == 60.0


def test_subscription_diff() -> None:
    assert subscription_diff({"A", "B"}, {"B", "C"}) == (["C"], ["A"])
    assert subscription_diff(set(), set()) == ([], [])


async def test_persistent_errors_after_login_dont_reconnect_every_second() -> None:
    """A 409 after each subscribe (plan lacks news) waits 5 minutes, every time."""
    sockets = [
        FakeSocket([CONNECTED, AUTHED, [{"T": "error", "code": 409, "msg": "insufficient"}]])
        for _ in range(3)
    ]
    h = Harness(sockets, lambda n: ["ACMR"])
    await h.run(lambda h: len(h.delays) >= 3)
    assert h.delays[:3] == [300.0, 300.0, 300.0]


async def test_quick_drops_after_login_keep_growing_the_backoff() -> None:
    sockets = [FakeSocket([CONNECTED, AUTHED, ConnectionResetError()]) for _ in range(3)]
    h = Harness(sockets, lambda n: ["ACMR"])
    await h.run(lambda h: len(h.delays) >= 3)
    assert h.delays[:3] == [1.0, 2.0, 4.0]  # login alone doesn't reset it
