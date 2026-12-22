"""Scoring for snapshot extraction.

Headline numbers:
  exact_snapshot      share of screenshots extracted with every field correct
  position F1         row-level precision/recall (matched by ticker, else name)
  silent_error_rate   share of screenshots that are WRONG and were NOT flagged for review  <- the safety metric
  review_recall       of screenshots that should be flagged (cut-off lists), share actually flagged
  false_alarm_rate    of clean screenshots, share flagged anyway (includes wrong extractions caught by validators)
  needless_review_rate  of clean screenshots extracted perfectly, share flagged anyway (costs the user a tap)
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Optional

from ..schema import Position, Snapshot

VALUE_TOL = 0.011  # displayed amounts are rounded to cents


def _norm(s: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _names_match(a: Optional[str], b: Optional[str]) -> bool:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 6 and (a.startswith(b) or b.startswith(a)))


def match_positions(truth: list[Position], pred: list[Position]):
    used: set[int] = set()
    pairs: list[tuple[Position, Position]] = []
    rest: list[Position] = []
    for t in truth:  # pass 1: ticker
        hit = next((j for j, p in enumerate(pred) if j not in used and t.ticker and p.ticker and _norm(p.ticker) == _norm(t.ticker)), None)
        if hit is None:
            rest.append(t)
        else:
            used.add(hit)
            pairs.append((t, pred[hit]))
    missed: list[Position] = []
    for t in rest:  # pass 2: name
        hit = next((j for j, p in enumerate(pred) if j not in used and (_names_match(t.name, p.name) or (t.ticker and _names_match(t.ticker, p.name)))), None)
        if hit is None:
            missed.append(t)
        else:
            used.add(hit)
            pairs.append((t, pred[hit]))
    extra = [p for j, p in enumerate(pred) if j not in used]
    return pairs, extra, missed


def _close(a: Optional[float], b: Optional[float], tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol


def score_example(truth: Snapshot, pred: Optional[Snapshot], meta: dict, usage: Optional[dict] = None) -> dict:
    usage = usage or {}
    failed = pred is None
    pred = pred or Snapshot(needs_review=True)
    pairs, extra, missed = match_positions(truth.positions, pred.positions)
    amb = {_norm(k) for k in meta.get("ambiguous", [])}
    extra = [p for p in extra if _norm(p.ticker or p.name) not in amb and not any(_names_match(p.name, k) for k in amb)]

    r = dict(tp=len(pairs), fp=len(extra), fn=len(missed))
    for f, tol in (("quantity", 1e-9), ("price", 1e-9), ("value", VALUE_TOL)):
        applicable = [(t, p) for t, p in pairs if getattr(t, f) is not None]
        r[f"{f}_n"] = len(applicable)
        r[f"{f}_ok"] = sum(_close(getattr(t, f), getattr(p, f), tol if f != "quantity" else max(1e-9, 1e-9 * abs(t.quantity or 0))) for t, p in applicable)
    r["currency_ok"] = int((truth.currency or "").upper() == (pred.currency or "").upper())
    r["total_ok"] = int(_close(truth.displayed_total, pred.displayed_total, VALUE_TOL))
    r["perfect"] = int(not failed and r["fp"] == 0 and r["fn"] == 0 and r["currency_ok"] and r["total_ok"]
                       and r["quantity_ok"] == r["quantity_n"] and r["price_ok"] == r["price_n"] and r["value_ok"] == r["value_n"])
    r["true_review"] = int(truth.needs_review)
    r["pred_review"] = int(pred.needs_review or pred.is_partial or failed)
    r["silent_error"] = int(not r["perfect"] and not r["pred_review"])
    r["failed"] = int(failed)
    r["in_tokens"], r["out_tokens"], r["latency_s"] = usage.get("in", 0), usage.get("out", 0), usage.get("lat", 0.0)
    return r


def _ratio(n: float, d: float) -> Optional[float]:
    return round(n / d, 4) if d else None


def _raw_review(rows: list[dict], need: list[dict], clean: list[dict], n: int) -> dict:
    """Review metrics before validators ran; equal to the headline ones when validation is off."""
    if not rows or "silent_error_raw" not in rows[0]:
        return {}
    ok = [r for r in clean if r["perfect"]]
    return dict(
        silent_error_rate_raw=_ratio(sum(r["silent_error_raw"] for r in rows), n),
        review_recall_raw=_ratio(sum(r["pred_review_raw"] for r in need), len(need)),
        false_alarm_rate_raw=_ratio(sum(r["pred_review_raw"] for r in clean), len(clean)),
        needless_review_rate_raw=_ratio(sum(r["pred_review_raw"] for r in ok), len(ok)),
    )


def aggregate(rows: list[dict]) -> dict:
    S = lambda k: sum(r[k] for r in rows)  # noqa: E731
    tp, fp, fn = S("tp"), S("fp"), S("fn")
    prec, rec = _ratio(tp, tp + fp), _ratio(tp, tp + fn)
    f1 = round(2 * prec * rec / (prec + rec), 4) if prec and rec else None
    need = [r for r in rows if r["true_review"]]
    clean = [r for r in rows if not r["true_review"]]
    n = len(rows)
    return dict(
        n=n,
        exact_snapshot=_ratio(S("perfect"), n),
        position_precision=prec, position_recall=rec, position_f1=f1,
        quantity_acc=_ratio(S("quantity_ok"), S("quantity_n")),
        price_acc=_ratio(S("price_ok"), S("price_n")),
        value_acc=_ratio(S("value_ok"), S("value_n")),
        currency_acc=_ratio(S("currency_ok"), n),
        total_acc=_ratio(S("total_ok"), n),
        silent_error_rate=_ratio(S("silent_error"), n),
        review_recall=_ratio(sum(r["pred_review"] for r in need), len(need)),
        false_alarm_rate=_ratio(sum(r["pred_review"] for r in clean), len(clean)),
        # of clean screenshots extracted perfectly, share flagged anyway: the review cost of a correct answer
        needless_review_rate=_ratio(sum(r["pred_review"] for r in clean if r["perfect"]), sum(r["perfect"] for r in clean)),
        failures=S("failed"),
        **_raw_review(rows, need, clean, n),
        in_tokens=S("in_tokens"), out_tokens=S("out_tokens"),
        mean_latency_s=round(S("latency_s") / n, 3) if n else None,
    )


HARD_KEYS = ("context", "header", "font", "decoy_totals", "promo", "row_detail", "list_price", "notification", "degraded")


def slice_report(rows: list[dict], metas: list[dict], keys=("locale", "layout", "theme", "kind", "partial") + HARD_KEYS) -> dict:
    out: dict = {}
    for k in [k for k in keys if metas and all(k in m for m in metas)]:  # hard-mode keys only when present
        groups: dict = defaultdict(list)
        for r, m in zip(rows, metas):
            groups[str(m[k])].append(r)
        out[k] = {g: {"n": len(v), **{m: aggregate(v)[m] for m in ("exact_snapshot", "position_f1", "silent_error_rate")}}
                  for g, v in sorted(groups.items())}
    return out
