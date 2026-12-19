from folio import validate as V
from folio.evals.metrics import aggregate
from folio.evals.run import load_examples, run_eval
from folio.extractors.noisy import NoisyExtractor
from folio.extractors.oracle import OracleExtractor
from folio.schema import Position, Snapshot
from folio.synth.generate import generate_dataset


def snap(**kw):
    base = dict(account_name="X", currency="EUR", displayed_total=1300.0,
                positions=[Position(name="Apple Inc.", ticker="AAPL", quantity=4, price=300.0, value=1200.0),
                           Position(name="Vanguard S&P 500 ETF", ticker="VOO", quantity=0.25, price=400.0, value=100.0)])
    base.update(kw)
    return Snapshot(**base)


def codes(s, prev=None):
    return {i.code for i in V.check(s, prev)}


def test_clean_snapshot_passes():
    assert codes(snap()) == set()


def test_decimal_separator_misread_breaks_row_math_and_total():
    s = snap()
    s.positions[0].value = 1.2  # '1.200,00' read as 1.2
    assert {"row_math", "total_mismatch"} <= codes(s)


def test_dropped_row_breaks_total_unless_list_is_partial():
    s = snap()
    s.positions.pop()
    assert "total_mismatch" in codes(s)
    s.is_partial = True
    assert codes(s) == set()


def test_partial_list_cannot_exceed_total():
    assert "total_exceeded" in codes(snap(is_partial=True, displayed_total=1000.0))


def test_hidden_total_or_missing_values_skip_reconciliation():
    assert codes(snap(displayed_total=None)) == set()
    s = snap()
    s.positions[1].value = None
    s.positions[1].price = None
    assert codes(s) == set()


def test_currency_checks():
    assert "currency_missing" in codes(snap(currency=None))
    assert "currency_invalid" in codes(snap(currency="$"))
    assert "currency_changed" in codes(snap(currency="USD"), prev=snap(currency="MXN"))


def test_total_jump_vs_previous_import():
    prev = snap()
    s = snap(displayed_total=1300.0 * 18)  # e.g. MXN amount read as USD
    s.positions = []
    assert "total_jump" in codes(s, prev)
    assert "total_jump" not in codes(snap(displayed_total=1500.0, positions=[]), prev)


def test_duplicates():
    s = snap()
    s.positions.append(s.positions[0].model_copy())
    assert "duplicate_row" in codes(s)
    assert "duplicate_import" in codes(snap(), prev=snap())
    assert "duplicate_import" not in codes(snap(displayed_total=1301.0), prev=snap())


def test_low_confidence_and_negative():
    s = snap()
    s.positions[0].confidence = 0.5
    s.positions[1].quantity = -0.25
    assert {"low_confidence", "negative_amount"} <= codes(s)


def test_apply_flags_without_changing_numbers():
    s = snap()
    s.positions[0].value = 1.2
    out, issues = V.apply(s)
    assert out.needs_review and issues and len(out.review_reasons) == len(issues)
    assert out.positions[0].value == 1.2 and not s.needs_review  # input untouched, numbers untouched


def test_validators_never_fire_on_ground_truth(tmp_path):
    # false alarms cost the user a tap on every import; correct extractions must pass
    generate_dataset(tmp_path, n=120, seed=11)
    for e in load_examples(tmp_path):
        assert V.check(e.truth) == [], e.id


def test_validators_cut_silent_errors_of_noisy_extractor(tmp_path):
    generate_dataset(tmp_path, n=120, seed=5)
    ex = load_examples(tmp_path)
    truth = {str(e.image): e.truth for e in ex}
    a = aggregate(run_eval(ex, NoisyExtractor(truth), validate=True)[0])
    assert a["silent_error_rate"] < a["silent_error_rate_raw"]
    assert a["review_recall"] > a["review_recall_raw"]
    o = aggregate(run_eval(ex, OracleExtractor(truth), validate=True)[0])
    assert o["false_alarm_rate"] == 0.0 and o["silent_error_rate"] == 0.0
