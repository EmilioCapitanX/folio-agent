"""Hard mode: varied designs, decoy amounts, notifications and lossy images, with exact ground truth."""
import hashlib
import json

import pytest

from folio import validate as V
from folio.evals.metrics import aggregate, slice_report
from folio.evals.run import load_examples, run_eval
from folio.extractors.oracle import OracleExtractor
from folio.synth.generate import REQUIRED_GLYPHS, _available_fonts, _font, generate_dataset, missing_glyphs


@pytest.fixture(scope="module")
def hard(tmp_path_factory):
    d = tmp_path_factory.mktemp("hard")
    generate_dataset(d, n=80, seed=21, difficulty="hard")
    return d


def _rows(d):
    return [json.loads(l) for l in open(d / "labels.jsonl", encoding="utf-8")]


def test_easy_mode_is_unchanged_by_hard_mode(tmp_path):
    # hard mode must not shift the easy generator's random stream: existing results stay valid
    generate_dataset(tmp_path / "a", n=8, seed=7)
    generate_dataset(tmp_path / "b", n=8, seed=7, difficulty="easy")
    h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    assert (tmp_path / "a" / "labels.jsonl").read_text("utf-8") == (tmp_path / "b" / "labels.jsonl").read_text("utf-8")
    assert [h(p) for p in sorted((tmp_path / "a" / "images").glob("*.png"))] == \
           [h(p) for p in sorted((tmp_path / "b" / "images").glob("*.png"))]
    assert "difficulty" not in _rows(tmp_path / "a")[0]["meta"]


def test_hard_is_deterministic(tmp_path):
    generate_dataset(tmp_path / "a", n=6, seed=4, difficulty="hard")
    generate_dataset(tmp_path / "b", n=6, seed=4, difficulty="hard")
    assert (tmp_path / "a" / "labels.jsonl").read_text("utf-8") == (tmp_path / "b" / "labels.jsonl").read_text("utf-8")


def test_hard_covers_every_feature(hard):
    metas = [r["meta"] for r in _rows(hard)]
    for k in ("decoy_totals", "promo", "list_price", "notification", "degraded", "partial"):
        assert any(m[k] for m in metas) and not all(m[k] for m in metas), k
    assert {m["header"] for m in metas} == {"card", "banner", "plain"}
    assert {m["row_detail"] for m in metas} == {"money", "pct"}


def test_hard_truth_is_consistent_and_passes_validators(hard):
    # decoys must never leak into the truth, and validators must stay silent on correct answers
    for e in load_examples(hard):
        assert V.check(e.truth) == [], e.id
    for r in _rows(hard):
        if r["meta"]["layout"] == "list" and r["meta"]["kind"] != "bank":
            # regression: a screen mixed "qty @ price" rows with qty-only rows; now all rows or none
            prices = [p["price"] is not None for p in r["truth"]["positions"]]
            assert all(prices) == r["meta"]["list_price"] and (all(prices) or not any(prices)), r["id"]


def test_oracle_is_perfect_on_hard_and_slices_include_hard_features(hard):
    ex = load_examples(hard)
    rows, _ = run_eval(ex, OracleExtractor({str(e.image): e.truth for e in ex}))
    a = aggregate(rows)
    assert a["exact_snapshot"] == 1.0 and a["silent_error_rate"] == 0.0 and a["needless_review_rate"] == 0.0
    sl = slice_report(rows, [e.meta for e in ex])
    assert {"header", "decoy_totals", "degraded", "notification"} <= set(sl)


def test_every_font_in_use_renders_required_glyphs():
    # regression: Georgia drew the French thousands separator (U+202F) as a box; several fonts lacked arrows
    assert not missing_glyphs(_font(30)) and not missing_glyphs(_font(30, True))
    for reg, bold in _available_fonts():
        from PIL import ImageFont
        assert not missing_glyphs(ImageFont.truetype(reg, 30)), reg
        assert not missing_glyphs(ImageFont.truetype(bold, 30)), bold
    assert "\u202f" in REQUIRED_GLYPHS


def test_unknown_difficulty_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        generate_dataset(tmp_path, n=1, difficulty="extreme")


def test_overlap_guard_fires_when_text_cannot_fit():
    # regression: a long table value covered the price column (Verdana), yet the label said the price was readable
    from PIL import Image, ImageDraw
    from folio.schema import Position
    from folio.synth.generate import THEMES, OverlapError, _draw_hard_row, _font

    d = ImageDraw.Draw(Image.new("RGB", (720, 200)))
    s = dict(qty_str="41.8847", price_plain="3,134.55", value_str="MX$" + "9" * 40, change_str="-2.20 %")
    with pytest.raises(OverlapError):
        _draw_hard_row(d, _font, THEMES["light"], "table", 20, s, Position(name="Amazon.com Inc.", ticker="AMZN"), "#000")
    s["value_str"] = "MX$131,289.69"  # the real case: shrinks to fit instead of overlapping
    _draw_hard_row(d, _font, THEMES["light"], "table", 20, s, Position(name="Amazon.com Inc.", ticker="AMZN"), "#000")
