"""Deterministic checks on an extracted Snapshot. Anything that fails goes to human review.

The model is asked to flag its own doubts, but a confident misread is exactly the failure that matters,
so these checks use arithmetic the screenshot itself must satisfy, plus the previous import of the same
account when there is one. They never change numbers; they only add review reasons.

Checks:
  row_math          quantity x price must match value (catches '1.234,56' read as 1.23456)
  total_mismatch    visible rows must add up to the displayed total, unless the list is cut off
  total_exceeded    on a cut-off list, visible rows must not add up to MORE than the total
  currency_missing  / currency_invalid: no ISO 4217-looking code
  currency_changed  currency differs from the previous import of this account ('$' = USD vs MXN)
  currency_vs_account  currency differs from the currency the user set for the account
  currency_vs_symbol   the printed symbol cannot denote the currency read ('$' read as EUR): catches a model that
                       copies a wrong account setting, or misreads the symbol, without trusting it to notice
  account_changed   the app name differs from the previous import (screenshot filed under the wrong account?)
  holdings_replaced none of the previous import's assets appear: the wrong account, since the name is often not
                    on screen (hidden by a notification, or never shown by the app)
  total_jump        total moved more than JUMP_RATIO x vs the previous import (1000x misread, USD/MXN ~17-20x)
  duplicate_row     the same asset appears twice
  duplicate_import  identical to the previous import (same screenshot sent twice?)
  low_confidence    a row below MIN_CONFIDENCE
  negative_amount   negative quantity, price or value
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .numbers import currencies_for_symbol
from .portfolio import asset_key, row_key
from .schema import Position, Snapshot

MIN_CONFIDENCE = 0.8
ROW_REL_TOL = 0.01      # real apps round the displayed price, so allow 1%
ROW_ABS_TOL = 0.02
TOTAL_REL_TOL = 0.001   # displayed amounts are rounded to cents; allow one cent per row or 0.1%
JUMP_RATIO = 5.0
MIN_ROWS_TO_COMPARE = 2  # holdings_replaced needs at least this many rows on both screens
_ISO = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class Issue:
    code: str
    message: str


def _total_tol(total: float, rows: int) -> float:
    return max(0.01 * max(rows, 1), TOTAL_REL_TOL * abs(total))


def check(snap: Snapshot, previous: Optional[Snapshot] = None, expected_currency: Optional[str] = None) -> list[Issue]:
    issues: list[Issue] = []
    add = lambda code, msg: issues.append(Issue(code, msg))  # noqa: E731

    for p in snap.positions:
        label = p.ticker or p.name
        if any(v is not None and v < 0 for v in (p.quantity, p.price, p.value)):
            add("negative_amount", f"{label}: negative amount")
        if p.confidence < MIN_CONFIDENCE:
            add("low_confidence", f"{label}: confidence {p.confidence:.2f}")
        if p.quantity is not None and p.price is not None and p.value is not None:
            expected = p.quantity * p.price
            if abs(expected - p.value) > max(ROW_ABS_TOL, ROW_REL_TOL * abs(expected)):
                add("row_math", f"{label}: {p.quantity} x {p.price} = {expected:.2f}, but value read as {p.value}")

    keys = [row_key(p) for p in snap.positions]
    for k in sorted({k for k in keys if k != "|" and keys.count(k) > 1}):
        add("duplicate_row", f"{k.strip('|').replace('|', ' ')} appears {keys.count(k)} times")

    values = [p.value for p in snap.positions]
    if snap.displayed_total is not None and values and None not in values:
        s, t = sum(values), snap.displayed_total
        tol = _total_tol(t, len(values))
        if snap.is_partial:
            if s > t + tol:
                add("total_exceeded", f"visible rows sum to {s:.2f}, more than the total {t:.2f}")
        elif abs(s - t) > tol:
            hint = " (rows missing or list cut off?)" if s < t else ""
            add("total_mismatch", f"rows sum to {s:.2f} but total shows {t:.2f}{hint}")

    cur = (snap.currency or "").upper()
    if not cur:
        add("currency_missing", "no currency read")
    elif not _ISO.match(cur):
        add("currency_invalid", f"{snap.currency!r} is not an ISO 4217 code")

    allowed = currencies_for_symbol(snap.currency_symbol)
    if cur and allowed is not None and cur not in allowed:
        add("currency_vs_symbol", f"{snap.currency_symbol!r} on screen cannot mean {cur}")

    if expected_currency and cur and cur != expected_currency.upper():
        add("currency_vs_account", f"read {cur}, but this account is set to {expected_currency.upper()}")

    if previous is not None:
        prev_cur = (previous.currency or "").upper()
        if cur and prev_cur and cur != prev_cur:
            add("currency_changed", f"currency {cur}, previous import was {prev_cur}")
        a_name, b_name = _name(snap.account_name), _name(previous.account_name)
        if a_name and b_name and a_name not in b_name and b_name not in a_name:  # allow truncated names
            add("account_changed", f"screen shows {snap.account_name!r}, previous import was {previous.account_name!r}")
        old, new = {asset_key(p) for p in previous.positions} - {""}, {asset_key(p) for p in snap.positions} - {""}
        if len(old) >= MIN_ROWS_TO_COMPARE and len(new) >= MIN_ROWS_TO_COMPARE and not old & new:
            add("holdings_replaced", f"none of the previous import's {len(old)} assets appear: wrong account?")
        a, b = snap.displayed_total, previous.displayed_total
        if a and b and a > 0 and b > 0 and max(a / b, b / a) > JUMP_RATIO:
            add("total_jump", f"total {a:.2f} vs {b:.2f} last time ({a / b:.3g}x)")
        if _fingerprint(snap) == _fingerprint(previous):
            add("duplicate_import", "identical to the previous import of this account")
    return issues


def _name(s: Optional[str]) -> str:
    return re.sub(r"[^a-z]", "", (s or "").lower())  # letters only: masked digits like '•••• 3912' vary


def _fingerprint(s: Snapshot) -> tuple:
    rows = sorted((row_key(p), p.quantity, p.price, p.value) for p in s.positions)
    return ((s.currency or "").upper(), s.displayed_total, tuple(rows))


def apply(snap: Snapshot, previous: Optional[Snapshot] = None,
          expected_currency: Optional[str] = None) -> tuple[Snapshot, list[Issue]]:
    """Return a copy with needs_review set and reasons appended if any check fails. Numbers are untouched."""
    issues = check(snap, previous, expected_currency)
    out = snap.model_copy(deep=True)
    if issues:
        out.needs_review = True
        out.review_reasons = out.review_reasons + [f"{i.code}: {i.message}" for i in issues]
    return out, issues
