import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from folio.numbers import parse_number
from folio.schema import Snapshot
from folio.synth.generate import H, W, generate_dataset


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    d = tmp_path_factory.mktemp("synth")
    generate_dataset(d, n=40, seed=3)
    return d


def _rows(d: Path):
    return [json.loads(line) for line in open(d / "labels.jsonl", encoding="utf-8")]


def test_images_and_labels_exist(dataset):
    rows = _rows(dataset)
    assert len(rows) == 40
    for r in rows:
        assert Image.open(dataset / r["image"]).size == (W, H)
        Snapshot.model_validate(r["truth"])


def test_same_seed_is_deterministic(dataset, tmp_path):
    generate_dataset(tmp_path, n=10, seed=3)
    a = _rows(dataset)[:10]
    b = _rows(tmp_path)
    assert [x["truth"] for x in a] == [x["truth"] for x in b]
    h = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()  # noqa: E731
    assert [h(dataset / x["image"]) for x in a] == [h(tmp_path / x["image"]) for x in b]


def test_truth_is_internally_consistent(dataset):
    for r in _rows(dataset):
        t, m = r["truth"], r["meta"]
        for p in t["positions"]:
            if p["quantity"] is not None and p["price"] is not None:  # list layout shows no price
                assert p["value"] == pytest.approx(round(p["quantity"] * p["price"], 2), abs=0.01)
        if not m["partial"] and t["displayed_total"] is not None:
            assert t["displayed_total"] == pytest.approx(sum(p["value"] for p in t["positions"]), abs=0.05)
        assert t["needs_review"] == m["partial"]
        if m["hidden_total"]:
            assert t["displayed_total"] is None


def test_dataset_covers_the_hard_cases():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        generate_dataset(td, n=120, seed=11)
        metas = [r["meta"] for r in _rows(Path(td))]
    assert {m["locale"] for m in metas} == {"en_US", "es_MX", "es_ES", "fr_FR"}
    assert {m["layout"] for m in metas} == {"list", "cards", "table"}
    assert {m["theme"] for m in metas} == {"light", "dark"}
    assert any(m["partial"] for m in metas) and any(m["hidden_total"] for m in metas)


def test_font_renders_currency_and_separator_glyphs():
    # regression: on Windows the generator fell back to Pillow's default font, which drew '€', '•', '×'
    # and '…' as boxes, so screenshots were unreadable while labels still said EUR
    from PIL import Image, ImageDraw
    from folio.synth.generate import _font

    def draw(f, ch):
        im = Image.new("L", (80, 80))
        ImageDraw.Draw(im).text((5, 5), ch, font=f, fill=255)
        return im.tobytes()

    for bold in (False, True):
        f = _font(30, bold)
        notdef = draw(f, "\U000F0000")  # a private-use code point no font covers
        for ch in "€•×…$":
            assert draw(f, ch) != notdef, (ch, bold)


def test_list_layout_labels_have_no_unit_price(tmp_path):
    # regression: the list layout never draws a unit price, but labels expected one, so a model that
    # correctly answered "not shown" was scored as a silent error
    import json
    from folio.synth.generate import generate_dataset

    generate_dataset(tmp_path, n=60, seed=7)
    rows = [json.loads(l) for l in open(tmp_path / "labels.jsonl", encoding="utf-8")]
    lists = [r for r in rows if r["meta"]["layout"] == "list"]
    assert lists
    assert all(p["price"] is None for r in lists for p in r["truth"]["positions"])
    others = [r for r in rows if r["meta"]["layout"] != "list" and r["meta"]["kind"] != "bank"]
    assert any(p["price"] is not None for r in others for p in r["truth"]["positions"])


def test_partial_lists_hide_at_least_one_whole_row(tmp_path):
    # regression: with one extra row, a fully readable last card made a complete screen "partial"
    import json
    from folio.synth.generate import generate_dataset

    generate_dataset(tmp_path, n=200, seed=13)
    rows = [json.loads(l) for l in open(tmp_path / "labels.jsonl", encoding="utf-8")]
    partial = [r["meta"] for r in rows if r["meta"]["partial"]]
    assert partial and all(m["n_positions_total"] >= m["capacity"] + 2 for m in partial)


def test_mexican_listings_have_peso_level_prices_only_in_mxn(tmp_path):
    # regression: Mexican stocks were priced at peso levels but labelled USD/EUR
    import json
    from folio.synth.generate import generate_dataset

    generate_dataset(tmp_path, n=300, seed=17)
    seen = 0
    for l in open(tmp_path / "labels.jsonl", encoding="utf-8"):
        r = json.loads(l)
        for p in r["truth"]["positions"]:
            if p["ticker"] in ("WALMEX", "FEMSAUBD", "GFNORTEO") and p["price"] is not None:
                seen += 1
                lo, hi = (30, 250) if r["truth"]["currency"] == "MXN" else (2, 15)
                assert lo <= p["price"] <= hi, (r["id"], p["ticker"], p["price"], r["truth"]["currency"])
    assert seen
