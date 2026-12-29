"""Company master and the owner CLI against real Postgres as app_rw (1a.1b).

Every test uses its own random exchange code and CIKs, so a refresh here never touches
real listings or other tests' rows (a run manages only the exchanges it is given).
"""

import secrets
import string
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.cli import users, watch
from finance.core.config import get_config
from finance.core.crypto import CryptoService, KeyMaterial, field_aad
from finance.core.db import UserScope, scoped_session, shared_session
from finance.ingest import company_master as cm
from finance.ingest.adapters.openfigi import FigiQuery, FigiResult
from finance.ingest.adapters.sec_tickers import SecListing
from finance.ingest.base import EventKind, NormalizedEvent
from finance.ingest.matching import CompanyMatcher, Method, SqlCompanyRepository

pytestmark = pytest.mark.integration

D1, D2 = date(2026, 12, 29), date(2026, 12, 30)


def _letters(n: int) -> str:
    return "".join(secrets.choice(string.ascii_uppercase) for _ in range(n))


def _mic() -> str:
    return "Q" + _letters(3)


def _cik() -> str:
    return str(9_000_000_000 + secrets.randbelow(999_999_999))


async def _sync(rw: AsyncEngine, listings: list[SecListing], mic: str, day: date) -> dict[str, int]:
    async with shared_session(rw) as s:
        return await cm.apply_sync(s, listings, {mic}, day)


async def _listings(rw: AsyncEngine, mic: str) -> list[tuple[str, str, date, date | None]]:
    async with shared_session(rw) as s:
        rows = await s.execute(
            text(
                "SELECT c.name, l.ticker, l.valid_from, l.valid_to FROM ref.listing l "
                "JOIN ref.company c USING (company_id) WHERE l.exchange = :m "
                "ORDER BY l.ticker, l.valid_from"
            ),
            {"m": mic},
        )
        return [tuple(r) for r in rows]  # type: ignore[misc]


async def test_refresh_is_idempotent_and_point_in_time(rw: AsyncEngine) -> None:
    mic, cik_a, cik_b = _mic(), _cik(), _cik()
    name_a, name_b = f"Zorblax {_letters(5)} Inc", f"Quintor {_letters(5)} Corp"
    t1, t2 = _letters(5), _letters(5)
    day1 = [SecListing(cik_a, name_a, t1, mic), SecListing(cik_b, name_b, t2, mic)]

    first = await _sync(rw, day1, mic, D1)
    assert (first["new_companies"], first["opened"]) == (2, 2)
    again = await _sync(rw, day1, mic, D1)
    assert all(v == 0 for k, v in again.items() if k != "listings")

    # Day 2: company A's ticker moves to company B; A has no listing left.
    day2 = [SecListing(cik_b, name_b, t2, mic), SecListing(cik_b, name_b, t1, mic)]
    moved = await _sync(rw, day2, mic, D2)
    assert (moved["closed"], moved["opened"], moved["delisted"]) == (1, 1, 1)
    rows = await _listings(rw, mic)
    assert (name_a, t1, D1, D2) in rows  # closed, never deleted
    assert (name_b, t1, D2, None) in rows
    assert (name_b, t2, D1, None) in rows
    async with shared_session(rw) as s:
        status = await s.execute(
            text(
                "SELECT c.status FROM ref.company c JOIN ref.identifier i USING (company_id) "
                "WHERE i.scheme = 'cik' AND i.value = :v"
            ),
            {"v": cik_a.zfill(10)},
        )
        assert status.scalar_one() == "delisted"

    # Day 3: A is back under its old ticker's replacement; it becomes active again.
    t3 = _letters(5)
    back = await _sync(rw, [*day2, SecListing(cik_a, name_a, t3, mic)], mic, date(2026, 12, 31))
    assert (back["opened"], back["reactivated"]) == (1, 1)


async def test_matcher_links_through_sec_aliases_and_cik(rw: AsyncEngine) -> None:
    mic, cik = _mic(), _cik()
    word = "Vexor" + _letters(4).lower()
    await _sync(rw, [SecListing(cik, f"{word} Dynamics Inc", _letters(5), mic)], mic, D1)
    now = datetime.now(UTC)

    def ev(title: str, ciks: list[str] | None = None) -> NormalizedEvent:
        return NormalizedEvent(
            source="t", source_item_id=uuid4().hex, kind=EventKind.NEWS, published_at=now,
            received_at=now, title=title, body="", ciks=ciks or [], raw={},
        )  # fmt: skip

    async with shared_session(rw) as s:
        matcher = CompanyMatcher(SqlCompanyRepository(s))
        by_name = await matcher.match(ev(f"{word} Dynamics wins a contract"))
        assert [(m.method, m.status) for m in by_name] == [(Method.ALIAS, "linked")]
        by_cik = await matcher.match(ev("Form 8-K filed", ciks=[cik.lstrip("0")]))
        assert [(m.company_id, m.method) for m in by_cik] == [(by_name[0].company_id, Method.CIK)]


async def test_figi_identifiers_add_and_close(rw: AsyncEngine) -> None:
    mic, cik, ticker = _mic(), _cik(), _letters(5)
    await _sync(rw, [SecListing(cik, f"Figtest {_letters(5)} Inc", ticker, mic)], mic, D1)
    async with shared_session(rw) as s:
        cid = (
            await s.execute(
                text("SELECT company_id FROM ref.listing WHERE exchange = :m"), {"m": mic}
            )
        ).scalar_one()
    q = FigiQuery(ticker, mic)
    target = [(UUID(str(cid)), q)]
    async with shared_session(rw) as s:
        first = await cm.apply_figi(s, target, {q: FigiResult("F1", "F1", "S1", None)}, D1)
    assert (first["added"], first["closed"]) == (2, 0)
    async with shared_session(rw) as s:
        later = await cm.apply_figi(s, target, {q: FigiResult("F2", "F2", "S1", None)}, D2)
    assert (later["added"], later["closed"]) == (1, 1)
    async with shared_session(rw) as s:
        rows = await s.execute(
            text(
                "SELECT value, valid_to FROM ref.identifier WHERE company_id = :c "
                "AND scheme = 'figi_composite' ORDER BY value"
            ),
            {"c": cid},
        )
        assert [tuple(r) for r in rows] == [("F1", D2), ("F2", None)]


async def _two_users(rw: AsyncEngine) -> tuple[UUID, UUID]:
    crypto = CryptoService(KeyMaterial.from_config(get_config()))
    a = await users.add_user("Owner A", f"a-{uuid4().hex}@example.org", "admin",
                             engine=rw, crypto=crypto)  # fmt: skip
    b = await users.add_user("Member B", None, "member", engine=rw, crypto=crypto)
    return a, b


async def test_user_add_encrypts_and_rejects_duplicate_emails(rw: AsyncEngine) -> None:
    crypto = CryptoService(KeyMaterial.from_config(get_config()))
    email = f"dup-{uuid4().hex}@example.org"
    uid = await users.add_user("Rohan Test", email, "member", engine=rw, crypto=crypto)
    async with scoped_session(UserScope(uid), rw) as s:
        row = (
            await s.execute(
                text("SELECT enc_display_name, enc_email, email_bidx FROM auth.app_user")
            )
        ).one()
        aad = field_aad("auth.app_user", "enc_display_name", uid, uid)
        assert await crypto.decrypt(s, uid, aad, bytes(row.enc_display_name)) == b"Rohan Test"
        assert b"Rohan" not in bytes(row.enc_display_name)
        assert bytes(row.email_bidx) == crypto.blind_index("email", email.upper())
        audit = await s.execute(
            text("SELECT action FROM auth.audit_log WHERE subject_user_id = :u"), {"u": uid}
        )
        assert audit.scalar_one() == "user.created"
    with pytest.raises(users.UserExistsError):
        await users.add_user("Someone Else", email.upper(), "member", engine=rw, crypto=crypto)


async def test_watch_commands_stay_inside_the_users_scope(rw: AsyncEngine) -> None:
    mic, t1, t2 = _mic(), _letters(5), _letters(5)
    await _sync(
        rw,
        [
            SecListing(_cik(), f"Watchco {_letters(4)} Inc", t1, mic),
            SecListing(_cik(), f"Watchco {_letters(4)} Corp", t2, mic),
        ],
        mic,
        D1,
    )
    a, b = await _two_users(rw)
    assert await watch.add(a, [t1.lower(), t2], engine=rw) == 2
    assert await watch.add(a, [t1], engine=rw) == 0  # already there
    assert await watch.add(b, [t2], engine=rw) == 1
    assert sorted(w.ticker for w in await watch.listing(a, engine=rw)) == sorted([t1, t2])
    assert [w.ticker for w in await watch.listing(b, engine=rw)] == [t2]
    # B removing t1 touches nothing of A's.
    assert await watch.remove(b, [t1], engine=rw) == 0
    assert len(await watch.listing(a, engine=rw)) == 2
    assert await watch.remove(a, [t1], engine=rw) == 1
    with pytest.raises(watch.WatchError, match="unknown ticker"):
        await watch.add(a, ["NOSUCHTICKERX"], engine=rw)
    with pytest.raises(watch.WatchError, match="no such user"):
        await watch.add(uuid4(), [t2], engine=rw)


async def test_ambiguous_ticker_needs_an_exchange(rw: AsyncEngine) -> None:
    m1, m2, t = _mic(), _mic(), _letters(5)
    await _sync(rw, [SecListing(_cik(), f"Dual {_letters(4)} Inc", t, m1)], m1, D1)
    await _sync(rw, [SecListing(_cik(), f"Dual {_letters(4)} Corp", t, m2)], m2, D1)
    a, _ = await _two_users(rw)
    with pytest.raises(watch.WatchError, match="several exchanges"):
        await watch.add(a, [t], engine=rw)
    assert await watch.add(a, [t], exchange=m2, engine=rw) == 1


async def test_closed_watched_listings_are_flagged_and_removable(rw: AsyncEngine) -> None:
    mic, cik, t = _mic(), _cik(), _letters(5)
    name = f"Movco {_letters(4)} Inc"
    await _sync(rw, [SecListing(cik, name, t, mic)], mic, D1)
    a, _ = await _two_users(rw)
    assert await watch.add(a, [t], engine=rw) == 1
    # The company delists: the refresh reports the watched listing it closed.
    gone = await _sync(rw, [], mic, D2)
    assert (gone["closed"], gone["watched_closed"]) == (1, 1)
    (row,) = await watch.listing(a, engine=rw)
    assert row.closed
    # Removing works on the closed listing, by ticker.
    assert await watch.remove(a, [t.lower()], engine=rw) == 1
    assert await watch.listing(a, engine=rw) == []
