"""Small text helpers: entities, links and normalisation."""

import re
from urllib.parse import urlparse

ORDER_ID_RE = re.compile(r"\b([A-Z]{2,5}-\d{4,8})\b")
AMOUNT_RE = re.compile(
    r"(?:(?:[$€£₹])\s?\d[\d,]*(?:\.\d{1,2})?|\b(?:rs\.?|inr|usd|eur)\s?\d[\d,]*(?:\.\d{1,2})?|\b\d[\d,]*(?:\.\d{1,2})?\s?(?:rupees|dollars|euros|inr|usd))",
    re.IGNORECASE,
)
LINK_RE = re.compile(r"\bhttps?://[^\s<>\"')\]]+", re.IGNORECASE)
BARE_DOMAIN_LINK_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s<>\"')\]]*)?", re.IGNORECASE)
IP_HOST_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def normalise(text: str) -> str:
    """Lower-case, straighten quotes and collapse whitespace, for keyword matching."""
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().lower()


def order_ids(text: str) -> list[str]:
    return list(dict.fromkeys(ORDER_ID_RE.findall(text)))


def amounts(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip() for m in AMOUNT_RE.finditer(text)))


def links(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).rstrip(".,;:") for m in LINK_RE.finditer(text)))


def host_of(url: str) -> str:
    if "://" not in url:
        url = "http://" + url
    return (urlparse(url).hostname or "").lower()


def domain_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in allowed)


def amount_value(amount: str) -> float | None:
    digits = re.sub(r"[^\d.]", "", amount.replace(",", ""))
    try:
        return float(digits)
    except ValueError:
        return None


def count_hits(text: str, patterns: list[str]) -> int:
    return sum(1 for p in patterns if re.search(p, text))
