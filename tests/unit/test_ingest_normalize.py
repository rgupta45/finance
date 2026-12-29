"""Text normalization, figure extraction, URL cleaning and ticker spotting."""

import pytest

from finance.ingest.normalize import (
    canonical_ticker,
    clean_url,
    extract_numbers,
    extract_tickers,
    normalize_text,
    strip_boilerplate,
)


@pytest.mark.parametrize(
    "raw",
    [
        "SAN JOSE, Calif., Jan. 5, 2027 -- Acme announced",
        "NEW YORK, Dec. 29, 2026 /PRNewswire/ -- Acme announced",
        "LONDON, Dec. 29, 2026 -- Acme announced",
        "(Reuters) - Acme announced",
        "ACME ANNOUNCED",
    ],
)
def test_datelines_and_wire_tags_are_removed(raw: str) -> None:
    assert normalize_text(raw) == "acme announced"


def test_a_normal_sentence_with_a_date_is_kept() -> None:
    text = "Acme said revenue rose. Next, Jan. 5, 2027 -- more"
    assert "next jan 5 2027" in normalize_text(text)
    assert strip_boilerplate("plain text") == "plain text"


def test_normalize_handles_none_and_unicode() -> None:
    assert normalize_text(None) == ""
    full_width = "\uff21\uff43\uff4d\uff45"  # "Acme" in full-width letters
    assert normalize_text(full_width + "\u00a0  rose") == "acme rose"


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("a deal worth $2B", "money", 2e9),
        ("a deal worth $20B", "money", 2e10),
        ("a deal worth $2 billion", "money", 2e9),
        ("a deal worth $2,000 million", "money", 2e9),
        ("raised USD 300 mn", "money", 3e8),
        ("earned $0.45 per share", "per_share", 0.45),
        ("sales rose 4 percent", "percent", 4.0),
        ("sales rose 12.5%", "percent", 12.5),
        ("sold 3 million units", "count", 3e6),
    ],
)
def test_figures_are_extracted_in_base_units(text: str, kind: str, value: float) -> None:
    found = {(n.kind, n.value) for n in extract_numbers(text)}
    assert (kind, value) in found


def test_money_isnt_also_counted_and_duplicates_collapse() -> None:
    nums = extract_numbers("a $2 billion deal, yes $2 billion")
    assert [(n.kind, n.value) for n in nums] == [("money", 2e9)]
    assert extract_numbers(None) == []


def test_clean_url() -> None:
    assert (
        clean_url("HTTP://www.Example.com/news/story/?utm_source=x&b=2&a=1&fbclid=z#frag")
        == "https://example.com/news/story?a=1&b=2"
    )
    assert clean_url("mailto:x@example.com") is None
    assert clean_url(None) is None


def test_tickers_from_exchange_tags_and_cashtags() -> None:
    text = "Acme (NASDAQ: ACME) and Berkshire (NYSE: BRK.B) rose; $NVDA too. Cost $5."
    assert sorted(extract_tickers(text)) == ["ACME", "BRK.B", "NVDA"]


@pytest.mark.parametrize("text", ["sales rose 5-10%", "between $5-$6", "guided 3-4% growth"])
def test_ranges_are_not_negative(text: str) -> None:
    assert all(n.value > 0 for n in extract_numbers(text))


def test_real_minus_signs_stay() -> None:
    assert [n.value for n in extract_numbers("margin fell -3%")] == [-3.0]
    assert [n.value for n in extract_numbers("a loss of -$2 million")] == [-2e6]


def test_bad_ports_dont_raise() -> None:
    assert clean_url("http://example.com:99999/a") is None
    assert clean_url("http://example.com:abc/a") is None
    assert clean_url("http://example.com:8080/a") == "https://example.com:8080/a"


@pytest.mark.parametrize("raw", ["BRK-B", "brk.b", "BRK/B", "BRK B", " BRK--B "])
def test_every_share_class_spelling_becomes_the_stored_form(raw: str) -> None:
    assert canonical_ticker(raw) == "BRK.B"
    assert canonical_ticker(" nvda ") == "NVDA"


def test_all_adapters_agree_on_share_class_tickers() -> None:
    from finance.ingest.adapters.alpaca import alpaca_symbol, from_alpaca_symbol
    from finance.ingest.adapters.finnhub import finnhub_symbol, from_finnhub_symbol
    from finance.ingest.adapters.halts import halt_ticker
    from finance.ingest.adapters.sec_tickers import normalize_ticker

    stored = normalize_ticker("BRK-B")  # what the SEC refresh writes to ref.listing
    for convert, symbol in [
        (from_alpaca_symbol, "BRK.B"),
        (from_finnhub_symbol, "BRK.B"),
        (halt_ticker, "BRK B"),
        (alpaca_symbol, "BRK.B"),
        (finnhub_symbol, "BRK.B"),
    ]:
        assert convert(symbol) == stored, convert.__name__
