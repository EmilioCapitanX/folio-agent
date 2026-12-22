"""Locale-aware number formatting and parsing.

Used by the synthetic generator now and by validators later. The hard cases for screenshots are
separator conventions: 1,234.56 (en_US, es_MX) vs 1.234,56 (es_ES) vs 1 234,56 (fr_FR).
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Locale:
    code: str
    thousands: str
    decimal: str
    symbol_prefix: bool


LOCALES: dict[str, Locale] = {
    "en_US": Locale("en_US", ",", ".", True),
    "es_MX": Locale("es_MX", ",", ".", True),
    "es_ES": Locale("es_ES", ".", ",", False),
    "fr_FR": Locale("fr_FR", "\u202f", ",", False),
}

# '$' is deliberately ambiguous in es_MX (MXN) vs en_US (USD): a real-world trap for extraction.
SYMBOLS: dict[tuple[str, str], str] = {
    ("en_US", "USD"): "$", ("en_US", "EUR"): "€", ("en_US", "MXN"): "MX$",
    ("es_MX", "MXN"): "$", ("es_MX", "USD"): "US$", ("es_MX", "EUR"): "€",
    ("es_ES", "EUR"): "€", ("es_ES", "USD"): "US$", ("es_ES", "MXN"): "MXN",
    ("fr_FR", "EUR"): "€", ("fr_FR", "USD"): "$US", ("fr_FR", "MXN"): "MXN",
}


# Which currencies a printed symbol can stand for. Used by the validators to check the model's currency against the
# symbol it says it saw, in code: a '$' can be USD or MXN (or another dollar/peso), never EUR.
_DOLLAR_LIKE = {"USD", "MXN", "CAD", "AUD", "NZD", "SGD", "HKD", "ARS", "CLP", "COP", "UYU", "TWD"}
SYMBOL_CURRENCIES: dict[str, set[str]] = {
    "$": _DOLLAR_LIKE, "US$": {"USD"}, "$US": {"USD"}, "USD$": {"USD"}, "MX$": {"MXN"}, "MEX$": {"MXN"},
    "€": {"EUR"}, "£": {"GBP"}, "¥": {"JPY", "CNY"},
}


def currencies_for_symbol(symbol: str | None) -> set[str] | None:
    """Currencies a printed symbol or code can mean; None if unknown (then no check is possible)."""
    if not symbol:
        return None
    s = re.sub(r"\s+", "", symbol)
    if s in SYMBOL_CURRENCIES:
        return SYMBOL_CURRENCIES[s]
    if re.fullmatch(r"[A-Z]{3}", s):  # a printed ISO code means exactly that currency
        return {s}
    return None


def format_number(value: float, decimals: int, locale: str) -> str:
    loc = LOCALES[locale]
    s = f"{abs(value):,.{decimals}f}"
    int_part, _, frac = s.partition(".")
    int_part = int_part.replace(",", loc.thousands)
    out = int_part + (loc.decimal + frac if frac else "")
    return ("-" if value < 0 else "") + out


def format_money(value: float, currency: str, locale: str, decimals: int = 2) -> str:
    loc = LOCALES[locale]
    sym = SYMBOLS.get((locale, currency), currency)
    num = format_number(abs(value), decimals, locale)
    sign = "-" if value < 0 else ""
    if loc.symbol_prefix:
        return f"{sign}{sym}{num}"
    return f"{sign}{num}\u00a0{sym}"


def parse_number(text: str, locale: str) -> float:
    """Parse a localized number, ignoring currency symbols and letters. Raises ValueError if malformed."""
    loc = LOCALES[locale]
    t = re.sub(r"\s+", "", text)
    negative = "-" in t or "\u2212" in t or (t.startswith("(") and t.endswith(")"))
    thousands = loc.thousands.strip()
    allowed = "0-9" + re.escape(thousands) + re.escape(loc.decimal)
    t = re.sub(f"[^{allowed}]", "", t)
    if thousands:
        # strict digit grouping: '1.234,56' is NOT a valid en_US number (it would silently become 1.23456)
        T, D = re.escape(thousands), re.escape(loc.decimal)
        if not re.fullmatch(rf"(?:\d{{1,3}}(?:{T}\d{{3}})+|\d+)(?:{D}\d+)?", t):
            raise ValueError(f"cannot parse {text!r} as {locale}: invalid digit grouping")
        t = t.replace(thousands, "")
    t = t.replace(loc.decimal, ".")
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        raise ValueError(f"cannot parse {text!r} as {locale}")
    v = float(t)
    return -v if negative else v
