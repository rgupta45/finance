"""Text cleanup and fact extraction shared by every adapter (C1 sections 5 and 6).

- `normalize_text`: the canonical form fingerprints and shingles are computed over.
- `clean_url`: drops tracking parameters, so the same story's link fingerprints alike.
- `extract_numbers`: key figures in a canonical form ("$2B" == "$2 billion" == "$2,000M").
- `extract_tickers`: tickers the text states outright ($NVDA, "(NASDAQ: NVDA)").

Deliberately conservative: a figure or name we fail to extract can only cause a missed
merge (a duplicate alert), never a wrong one (D-033).
"""

import re
import unicodedata
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from finance.ingest.base import ExtractedNumber

# Wire-service datelines and credits that differ between copies of the same story.
_BOILERPLATE = [
    # "NEW YORK, Dec. 29, 2026 /PRNewswire/ --" or "SAN JOSE, Calif., Jan. 5, 2027 --"
    # datelines at the very start: the city is in capitals, then an optional state. Runs
    # first, before the wire tag inside it is removed on its own.
    re.compile(
        r"^\s*[A-Z][A-Z .'-]{1,30},(?:\s*[A-Z][A-Za-z.]{1,10},)?\s*[A-Z][a-z]{2,8}\.?\s+"
        r"\d{1,2},\s*\d{4}\s*(?:/\s*[A-Za-z ]+\s*/)?\s*[-\u2013\u2014]+\s*"
    ),
    re.compile(r"^\s*\((?:reuters|ap|bloomberg|dow jones|afp)\)\s*[-\u2013\u2014]+\s*", re.I),
    re.compile(
        r"--\s*\(\s*(?:business wire|globe newswire|pr newswire|accesswire)\s*\)\s*--", re.I
    ),
    re.compile(
        r"/\s*(?:pr ?newswire|globe ?newswire|business ?wire|accesswire)\s*/\s*[-\u2013\u2014]*",
        re.I,
    ),
]
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACE = re.compile(r"\s+")

_TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "cmpid", "cmp", "ref",
    "ref_src", "referrer", "src", "source", "spm", "igshid", "yclid", "_hsenc", "_hsmi",
    "mkt_tok", "ncid", "sr_share", "smid", "taid", "guccounter", "feedref",
}  # fmt: skip


def strip_boilerplate(text: str) -> str:
    for pattern in _BOILERPLATE:
        text = pattern.sub(" ", text)
    return text


def normalize_text(text: str | None) -> str:
    """Lower case, no boilerplate, no punctuation, single spaces (NFKC-normalized)."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = strip_boilerplate(text).lower()
    text = _PUNCT.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def tokens(text: str | None) -> list[str]:
    """Words of the normalized text."""
    norm = normalize_text(text)
    return norm.split(" ") if norm else []


def clean_url(url: str | None) -> str | None:
    """Canonical link: lower-case scheme and host, no fragment, no tracking parameters,
    remaining parameters sorted, no trailing slash. None for anything that isn't http(s)."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port  # raises for a port out of range or not a number
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower().removeprefix("www.")
    if port and port not in (80, 443):
        host = f"{host}:{port}"
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    )
    path = parts.path.rstrip("/") or ""
    return urlunsplit(("https", host, path, urlencode(query), ""))


_SCALES = {
    "thousand": 1e3, "k": 1e3,
    "million": 1e6, "mn": 1e6, "mln": 1e6, "m": 1e6, "mm": 1e6,
    "billion": 1e9, "bn": 1e9, "bln": 1e9, "b": 1e9,
    "trillion": 1e12, "tn": 1e12, "t": 1e12,
}  # fmt: skip
# A dash is a minus sign only when it doesn't follow a digit, letter or "$" ("5-10%",
# "$5-$6" are ranges, not negatives).
_NEG = r"(?:(?<![\w$.])(?P<neg>-))?"
_NUM = r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_SCALE = r"(?:\s*(?P<scale>thousand|million|billion|trillion|mln|bln|mn|bn|tn|mm|k|m|b|t)\b)?"
_MONEY = re.compile(
    _NEG + r"(?:\$|\bUSD\s?|\bUS\$\s?)" + _NUM + _SCALE
    + r"(?P<per>\s*(?:per|a|/)\s*(?:diluted\s+)?share)?",
    re.IGNORECASE,
)  # fmt: skip
_PERCENT = re.compile(_NEG + _NUM + r"\s*(?:%|\s+per\s?cent\b|\s+pct\b)", re.IGNORECASE)
_COUNT = re.compile(
    r"(?<![$\w.,])" + _NUM + r"\s+(?P<scale>thousand|million|billion|trillion)\b", re.IGNORECASE
)
_SCALED_TOKEN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:thousand|million|billion|trillion)\b", re.I)


def _number(raw: str) -> float:
    return float(raw.replace(",", ""))


def extract_numbers(text: str | None) -> list[ExtractedNumber]:
    """Money (incl. per-share), percentages and scaled counts, de-duplicated by value."""
    if not text:
        return []
    text = unicodedata.normalize("NFKC", text)
    found: dict[tuple[str, float], ExtractedNumber] = {}
    money_spans: list[tuple[int, int]] = []

    def add(n: ExtractedNumber) -> None:
        found.setdefault(n.key(), n)

    for m in _MONEY.finditer(text):
        value = _number(m["num"]) * _SCALES.get((m["scale"] or "").lower(), 1.0)
        if m["neg"]:
            value = -value
        kind: Literal["money", "per_share"] = "per_share" if m["per"] else "money"
        add(ExtractedNumber(kind=kind, value=value, text=m.group(0).strip()))
        money_spans.append(m.span())
    for m in _PERCENT.finditer(text):
        value = -_number(m["num"]) if m["neg"] else _number(m["num"])
        add(ExtractedNumber(kind="percent", value=value, text=m.group(0).strip()))
    for m in _COUNT.finditer(text):
        if any(a <= m.start() < b for a, b in money_spans):
            continue  # already counted as money ("$2 billion")
        value = _number(m["num"]) * _SCALES[m["scale"].lower()]
        add(ExtractedNumber(kind="count", value=value, text=m.group(0).strip()))
    return sorted(found.values(), key=lambda n: (n.kind, n.value))


_CASHTAG = re.compile(r"(?<![\w$])\$([A-Z]{1,5}(?:\.[A-Z])?)\b")
_EXCHANGE_TAG = re.compile(
    r"\((?:NASDAQ|NYSE|NYSE American|NYSE Arca|AMEX|Nasdaq|NasdaqGS|NasdaqGM|NasdaqCM"
    r"|Cboe|OTC|OTCQX|OTCQB)"
    r"\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)\)"
)


def canonical_ticker(symbol: str) -> str:
    """The one ticker form we store and match: upper case, share classes with a dot.

    Sources disagree: the SEC writes "BRK-B", OpenFIGI "BRK/B", Nasdaq halts "BRK B",
    Alpaca and Finnhub "BRK.B". Every adapter, and the matcher, goes through this.
    """
    return re.sub(r"[\s/.\-]+", ".", symbol.strip().upper()).strip(".")


def extract_tickers(text: str | None) -> list[str]:
    """Tickers the text names explicitly, upper case, in order of first appearance."""
    if not text:
        return []
    seen: dict[str, None] = {}
    for pattern in (_EXCHANGE_TAG, _CASHTAG):
        for m in pattern.finditer(text):
            seen.setdefault(m.group(1).upper(), None)
    return list(seen)
