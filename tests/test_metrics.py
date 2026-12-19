from folio.evals.metrics import aggregate, score_example
from folio.schema import Position, Snapshot


def snap(**kw):
    base = dict(account_name="X", currency="EUR", displayed_total=300.0,
                positions=[Position(name="Apple Inc.", ticker="AAPL", quantity=2, price=100.0, value=200.0),
                           Position(name="Vanguard S&P 500 ETF", ticker="VOO", quantity=1, price=100.0, value=100.0)])
    base.update(kw)
    return Snapshot(**base)


META = {"ambiguous": []}


def test_perfect_match():
    r = score_example(snap(), snap(), META)
    assert r["perfect"] == 1 and r["silent_error"] == 0


def test_misread_decimal_separator_is_a_silent_error():
    bad = snap()
    bad.positions[0].value = 0.2  # 200,00 read wrongly
    r = score_example(snap(), bad, META)
    assert r["perfect"] == 0 and r["value_ok"] == 1 and r["silent_error"] == 1


def test_wrong_but_flagged_is_not_silent():
    bad = snap(needs_review=True)
    bad.positions.pop()
    r = score_example(snap(), bad, META)
    assert r["perfect"] == 0 and r["fn"] == 1 and r["silent_error"] == 0


def test_hallucinated_total_when_hidden_is_wrong():
    r = score_example(snap(displayed_total=None), snap(displayed_total=300.0), META)
    assert r["total_ok"] == 0


def test_cut_off_row_is_tolerated_but_other_extras_are_not():
    truth = snap(is_partial=True, needs_review=True)
    pred = snap(is_partial=True, needs_review=True)
    pred.positions.append(Position(name="Tesla Inc.", ticker="TSLA", value=1.0))
    assert score_example(truth, pred, {"ambiguous": ["TSLA"]})["fp"] == 0
    assert score_example(truth, pred, {"ambiguous": []})["fp"] == 1


def test_review_metrics_and_failure_handling():
    partial_truth = snap(is_partial=True, needs_review=True)
    rows = [
        score_example(partial_truth, snap(is_partial=True), META),   # caught
        score_example(snap(), snap(needs_review=True), META),         # false alarm
        score_example(snap(), None, META),                            # crash -> routed to review
    ]
    a = aggregate(rows)
    assert a["review_recall"] == 1.0
    assert a["false_alarm_rate"] == 1.0
    assert a["failures"] == 1


def test_needless_review_counts_only_correct_extractions():
    rows = [
        score_example(snap(), snap(needs_review=True), META),          # correct but flagged -> needless
        score_example(snap(), snap(displayed_total=1.0, needs_review=True), META),  # wrong and flagged -> a catch
    ]
    for r in rows:
        r.update(silent_error_raw=r["silent_error"], pred_review_raw=r["pred_review"])
    a = aggregate(rows)
    assert a["false_alarm_rate"] == 1.0 and a["needless_review_rate"] == 1.0
    assert aggregate(rows[1:])["needless_review_rate"] is None  # no correct extractions to judge
