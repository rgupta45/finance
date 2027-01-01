"""Point-in-time planning for the company master (D-021, D-141)."""

from uuid import UUID, uuid4

import pytest

from finance.ingest import company_master as cm
from finance.ingest.adapters.openfigi import FigiQuery, FigiResult
from finance.ingest.adapters.sec_tickers import SecListing

MICS = {"XNAS", "XNYS"}
A, B = uuid4(), uuid4()


def _held(cid: UUID, ticker: str, mic: str = "XNAS") -> cm.HeldListing:
    return cm.HeldListing(uuid4(), cid, ticker, mic)


def test_first_load_creates_companies_listings_and_aliases() -> None:
    plan = cm.plan_sync([SecListing("0000000001", "Acme Corp", "ACME", "XNAS")], {}, [], MICS)
    (cid,) = plan.new_companies.values()
    assert plan.names[cid] == "Acme Corp"
    assert plan.open == [(cid, "ACME", "XNAS")]
    assert {(t, c) for _, t, c in plan.aliases} == {("acme corp", 1.0), ("acme", 0.5)}
    assert not plan.close and not plan.delist


def test_unchanged_state_plans_nothing() -> None:
    by_cik = {"0000000001": cm.HeldCompany(A, "Acme Corp", "active")}
    held = [_held(A, "ACME")]
    plan = cm.plan_sync([SecListing("0000000001", "Acme Corp", "ACME", "XNAS")], by_cik, held, MICS)
    assert plan.counts() == dict.fromkeys(plan.counts(), 0)


def test_ticker_change_closes_and_opens() -> None:
    by_cik = {"0000000001": cm.HeldCompany(A, "Acme Corp", "active")}
    old = _held(A, "ACME")
    plan = cm.plan_sync(
        [SecListing("0000000001", "Acme Corp", "ACMX", "XNAS")], by_cik, [old], MICS
    )
    assert plan.close == [old.listing_id]
    assert plan.open == [(A, "ACMX", "XNAS")]
    assert not plan.delist  # still listed, under a new ticker


def test_exchange_move_and_ticker_reuse() -> None:
    by_cik = {
        "0000000001": cm.HeldCompany(A, "Acme Corp", "active"),
        "0000000002": cm.HeldCompany(B, "Beta Inc", "active"),
    }
    a_old, b_old = _held(A, "ACME", "XNYS"), _held(B, "BETA")
    sec = [
        SecListing("0000000001", "Acme Corp", "ACME", "XNAS"),  # moved exchange
        SecListing("0000000002", "Beta Inc", "BETA", "XNYS"),  # and BETA too
    ]
    plan = cm.plan_sync(sec, by_cik, [a_old, b_old], MICS)
    assert set(plan.close) == {a_old.listing_id, b_old.listing_id}
    assert set(plan.open) == {(A, "ACME", "XNAS"), (B, "BETA", "XNYS")}

    # A ticker taken over by another company: the old holder's listing closes.
    plan = cm.plan_sync([SecListing("0000000002", "Beta Inc", "ACME", "XNAS")],
                        by_cik, [_held(A, "ACME")], MICS)  # fmt: skip
    assert plan.open == [(B, "ACME", "XNAS")]
    assert plan.delist == {A}


def test_rename_keeps_old_aliases_and_adds_new() -> None:
    by_cik = {"0000000001": cm.HeldCompany(A, "Facebook Inc", "active")}
    plan = cm.plan_sync([SecListing("0000000001", "Meta Platforms Inc", "META", "XNAS")],
                        by_cik, [_held(A, "META")], MICS)  # fmt: skip
    assert plan.renamed == {A} and plan.names[A] == "Meta Platforms Inc"
    assert ("meta platforms", 0.95) in {(t, c) for _, t, c in plan.aliases}


def test_delisted_company_returns() -> None:
    by_cik = {"0000000001": cm.HeldCompany(A, "Acme Corp", "delisted")}
    plan = cm.plan_sync([SecListing("0000000001", "Acme Corp", "ACME", "XNAS")], by_cik, [], MICS)
    assert plan.reactivate == {A}


def test_listings_on_unmanaged_exchanges_are_left_alone() -> None:
    other = _held(A, "ACME", "XLON")
    plan = cm.plan_sync([], {}, [other], MICS)
    assert not plan.close and not plan.delist


def test_guard_refuses_a_truncated_list() -> None:
    cm.check_guard(950, 1000, 0.9)
    cm.check_guard(5, 50, 0.9)  # too few held to judge
    with pytest.raises(cm.RefreshRefused, match="refusing"):
        cm.check_guard(800, 1000, 0.9)


def test_plan_figi_adds_closes_and_holds_on_failures() -> None:
    q1, q2 = FigiQuery("ACME", "XNAS"), FigiQuery("ACME.B", "XNAS")
    held = {A: {("figi_composite", "OLD"), ("figi_share_class", "SC1")}}
    results: dict[FigiQuery, FigiResult | None] = {
        q1: FigiResult("NEW", "NEW", "SC1", "ACME CORP"),
        q2: FigiResult("NEW2", None, None, None),
    }
    plan = cm.plan_figi([(A, q1), (A, q2)], results, held)
    assert set(plan.add) == {(A, "figi_composite", "NEW"), (A, "figi_composite", "NEW2")}
    assert plan.close == [(A, "figi_composite", "OLD")]
    assert ("acme corp", 1.0) in {(t, c) for _, t, c in plan.aliases}
    # One listing failed to map: add what was found, close nothing.
    plan = cm.plan_figi([(A, q1), (A, q2)], {q1: results[q1], q2: None}, held)
    assert plan.add == [(A, "figi_composite", "NEW")]
    assert plan.close == []


def test_the_company_list_takes_a_pair_over_from_a_fund() -> None:
    # A fund (no CIK, D-147) holds ACME on XNAS; the SEC file now gives ACME there to a company.
    fund_listing = uuid4()
    plan = cm.plan_sync(
        [SecListing("0000000001", "Acme Corp", "ACME", "XNAS")],
        {},
        [],
        MICS,
        {("XNAS", "ACME"): fund_listing},
    )
    (cid,) = plan.new_companies.values()
    assert plan.close == [fund_listing]
    assert plan.open == [(cid, "ACME", "XNAS")]
    assert plan.counts()["taken_over"] == 1


def test_fund_pairs_the_company_list_doesnt_name_are_left_alone() -> None:
    plan = cm.plan_sync([], {}, [], MICS, {("XNAS", "VOO"): uuid4()})
    assert plan.counts() == dict.fromkeys(plan.counts(), 0)
