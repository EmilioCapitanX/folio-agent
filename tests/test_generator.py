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
            if p["quantity"] is not None:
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
