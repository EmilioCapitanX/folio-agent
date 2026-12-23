"""Merge several screenshots of ONE account into one snapshot, for lists too long for one screen.

The model reads each screenshot on its own; joining them is done here, in code, so the overlap between two scrolled
screens is removed by rule and every conflict is flagged instead of resolved by a guess.
"""
from __future__ import annotations

from .portfolio import asset_key, row_key
from .schema import Position, Snapshot
from .validate import ROW_ABS_TOL, _total_tol


def _same_row(a: Position, b: Position) -> bool:
    for x, y in ((a.quantity, b.quantity), (a.price, b.price), (a.value, b.value)):
        if x is None or y is None:
            continue
        if abs(x - y) > ROW_ABS_TOL:
            return False
    return True


def merge_snapshots(parts: list[Snapshot]) -> Snapshot:
    """parts in scroll order, top first. One part is returned unchanged."""
    if len(parts) == 1:
        return parts[0].model_copy(deep=True)
    reasons: list[str] = []
    for i, s in enumerate(parts, 1):
        reasons += [f"screenshot {i}: {r}" for r in s.review_reasons]

    def first(field):
        values = [getattr(s, field) for s in parts if getattr(s, field) is not None]
        return values[0] if values else None, sorted(set(values), key=str)

    name, _ = first("account_name")
    symbol, _ = first("currency_symbol")
    currency, currencies = first("currency")
    if len({c.upper() for c in currencies}) > 1:
        reasons.append(f"merge_currency: the screenshots show different currencies {currencies}")
    total, totals = first("displayed_total")
    if len(totals) > 1:
        reasons.append(f"merge_total: the screenshots show different totals {totals}")

    rows: list[Position] = []
    for s in parts:
        for p in s.positions:
            # overlap between two screens: the same asset with the same numbers, even if the (often truncated) name
            # was read a little differently. The same row with different numbers is a conflict, kept twice so the
            # validators see it. The same ticker with another name and other numbers is another holding.
            if any(asset_key(q) == asset_key(p) and _same_row(q, p) for q in rows if asset_key(p)):
                continue
            if any(row_key(q) == row_key(p) for q in rows):
                reasons.append(f"merge_conflict: {p.ticker or p.name} reads differently on two screenshots")
            rows.append(p)

    values = [p.value for p in rows]
    if total is not None and values and None not in values:
        s = sum(values)
        complete = abs(s - total) <= _total_tol(total, len(values))
        if not complete and s < total:
            reasons.append(f"merge_incomplete: the screenshots' rows add up to {s:.2f} of the total {total:.2f}; "
                           "part of the list may be missing")
        is_partial = not complete and s < total
    else:
        is_partial = parts[-1].is_partial  # no total to check against: trust the last screen

    return Snapshot(account_name=name, currency=currency, currency_symbol=symbol, displayed_total=total,
                    positions=rows, is_partial=is_partial,
                    needs_review=bool(reasons) or any(s.needs_review for s in parts), review_reasons=reasons)
