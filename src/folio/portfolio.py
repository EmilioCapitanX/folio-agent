"""Portfolio arithmetic on saved snapshots. Every number an answer quotes is computed here, never by the model.

No exchange rates are fetched: amounts stay in each account's currency unless the caller passes rates, so a
total is never silently converted at a rate nobody chose.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .schema import Position, Snapshot


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def asset_key(p: Position) -> str:
    """What is held: the ticker, else the name. Joins the same asset across accounts."""
    return _norm(p.ticker or p.name)


def row_key(p: Position) -> str:
    """One row of one account: ticker AND name, since an app can list one ticker twice
    ('USDC' and 'USDC in Vaults' are two holdings)."""
    return f"{_norm(p.ticker)}|{_norm(p.name)}"


USER_CONFIRMED_ALL_LISTED = "user confirmed all holdings are listed"


def completeness(s: Snapshot) -> str:
    """Whether the screenshot can show that every holding was captured. Without a total on screen it can't, and a
    list cut off exactly at a row boundary looks complete: the user has to confirm the count. approve_import records
    that confirmation as a review reason, so it outlives the approval."""
    if s.is_partial:
        return "cut_off: some holdings are not on the screenshot"
    values = [p.value for p in s.positions]
    if s.displayed_total is not None and values and None not in values:
        if abs(sum(values) - s.displayed_total) <= max(0.01 * len(values), 0.001 * abs(s.displayed_total)):
            return "verified: the rows add up to the total on screen"
        return "mismatch: the rows don't add up to the total on screen"
    if USER_CONFIRMED_ALL_LISTED in s.review_reasons:
        return "confirmed: the user said every holding is listed (no total on screen to check against)"
    return "unverified: no total on screen to check against; ask the user whether all holdings are listed"


def snapshot_total(s: Snapshot) -> Optional[float]:
    """The account's total: the one shown on screen, else the sum of the rows if the list is complete."""
    if s.displayed_total is not None:
        return s.displayed_total
    values = [p.value for p in s.positions]
    if values and None not in values and not s.is_partial:
        return round(sum(values), 2)
    return None


def unchecked_values(s: Snapshot) -> list[str]:
    """Names of holdings whose value code cannot confirm: no unit price to recompute it (quantity x price), and no
    displayed total the whole list reconciles against. Such a value rests only on the model's read, so a small
    misread would pass every arithmetic check silently; a person has to confirm the amount. When the rows add up to
    a total on screen, the sum is checked (to ~0.1%) and this returns nothing."""
    reconciled = (s.displayed_total is not None and not s.is_partial and bool(s.positions)
                  and all(p.value is not None for p in s.positions))
    if reconciled:
        return []
    return [p.name for p in s.positions if p.value is not None and (p.quantity is None or p.price is None)]


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(x, 2)


def diff(previous: Optional[Snapshot], current: Snapshot) -> dict:
    """What changed since the last approved import of the same account."""
    after = snapshot_total(current)
    if previous is None:
        return {"first_import": True, "total_after": _r(after)}
    before = snapshot_total(previous)
    out: dict = {
        "first_import": False,
        "total_before": _r(before),
        "total_after": _r(after),
        "total_change": _r(after - before) if before is not None and after is not None else None,
        "added": [], "removed": [], "changed": [],
    }
    old = {row_key(p): p for p in previous.positions}
    new = {row_key(p): p for p in current.positions}
    for k, p in new.items():
        if k not in old:
            out["added"].append(p.ticker or p.name)
            continue
        o = old[k]
        if (o.quantity, o.value) != (p.quantity, p.value):
            out["changed"].append({"asset": p.ticker or p.name, "quantity_before": o.quantity,
                                   "quantity_after": p.quantity, "value_before": o.value, "value_after": p.value})
    gone = [o.ticker or o.name for k, o in old.items() if k not in new]
    if current.is_partial:
        out["not_visible"] = gone   # the list is cut off: missing rows may just be off screen
    else:
        out["removed"] = gone
    return out


@dataclass
class AccountState:
    name: str
    currency: str
    as_of: Optional[str]          # when the latest approved snapshot was imported
    snapshot: Optional[Snapshot]  # None if nothing approved yet


def summary(accounts: list[AccountState], base_currency: Optional[str] = None,
            fx_rates: Optional[dict[str, float]] = None) -> dict:
    """Totals per account and per currency; with base_currency and fx_rates (units of base per 1 unit of each
    currency), also the converted grand total and allocation shares. Holdings are merged across accounts by ticker
    and currency."""
    rows, by_cur, unknown = [], {}, []
    holdings: dict[tuple[str, str], dict] = {}
    for a in accounts:
        total = snapshot_total(a.snapshot) if a.snapshot else None
        row = {"account": a.name, "currency": a.currency, "as_of": a.as_of, "total": _r(total)}
        rows.append(row)
        if total is None:
            unknown.append(a.name)
            seen = [p.value for p in a.snapshot.positions if p.value is not None] if a.snapshot else []
            if seen:  # a floor, never added to the totals
                row["at_least"] = _r(sum(seen))
                row["note"] = "no total: the visible holdings add up to at least this; some are missing or unvalued"
        else:
            by_cur[a.currency] = by_cur.get(a.currency, 0.0) + total
        # holdings come from every approved account, with or without a total, valued or not
        for p in (a.snapshot.positions if a.snapshot else []):
            h = holdings.setdefault((asset_key(p), a.currency), {
                "asset": p.ticker or p.name, "currency": a.currency, "quantity": 0.0, "value": None,
                "unvalued_rows": 0, "accounts": []})
            if p.value is None:
                h["unvalued_rows"] += 1
            else:
                h["value"] = (h["value"] or 0.0) + p.value
            h["quantity"] = None if h["quantity"] is None or p.quantity is None else h["quantity"] + p.quantity
            if a.name not in h["accounts"]:
                h["accounts"].append(a.name)

    out: dict = {
        "accounts": rows,
        "total_by_currency": {c: _r(v) for c, v in sorted(by_cur.items())},
        "accounts_without_total": unknown,
        "holdings": sorted(({**h, "value": _r(h["value"])} for h in holdings.values()),
                           key=lambda h: (h["currency"], h["value"] is None, -(h["value"] or 0))),
    }
    if base_currency:
        base = base_currency.upper()
        rates = {k.upper(): v for k, v in (fx_rates or {}).items()}
        rates[base] = 1.0
        missing = sorted(c for c in by_cur if c not in rates)
        conv = {r["account"]: r["total"] * rates[r["currency"]]
                for r in rows if r["total"] is not None and r["currency"] in rates}
        grand = sum(conv.values())
        out["converted"] = {
            "base_currency": base,
            "rates_used": {c: rates[c] for c in sorted(by_cur) if c in rates},
            "missing_rates": missing,
            "grand_total": _r(grand),
            "allocation_by_account_pct": {k: _r(100 * v / grand) for k, v in conv.items()} if grand else {},
            "allocation_by_currency_pct": {c: _r(100 * by_cur[c] * rates[c] / grand)
                                           for c in sorted(by_cur) if c in rates} if grand else {},
        }
    return out
