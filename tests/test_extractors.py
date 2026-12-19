import json
from pathlib import Path
from types import SimpleNamespace

from folio.evals.run import load_examples, run_eval
from folio.evals.metrics import aggregate
from folio.extractors.claude import TOOL_NAME, ClaudeExtractor
from folio.extractors.noisy import NoisyExtractor
from folio.extractors.oracle import OracleExtractor
from folio.synth.generate import generate_dataset


def test_oracle_is_perfect_and_noisy_is_worse_and_silent(tmp_path):
    generate_dataset(tmp_path, n=60, seed=5)
    ex = load_examples(tmp_path)
    truth = {str(e.image): e.truth for e in ex}
    perfect = aggregate(run_eval(ex, OracleExtractor(truth))[0])
    noisy = aggregate(run_eval(ex, NoisyExtractor(truth))[0])
    assert perfect["exact_snapshot"] == 1.0 and perfect["silent_error_rate"] == 0.0
    assert noisy["exact_snapshot"] < 1.0
    assert noisy["silent_error_rate"] > 0.0           # it never flags, so every error is silent
    assert noisy["review_recall"] == 0.0              # and it never flags partial screenshots either


class FakeClient:
    def __init__(self, payload):
        self.calls = []
        self.messages = SimpleNamespace(create=self._create)
        self._payload = payload

    def _create(self, **kw):
        self.calls.append(kw)
        block = SimpleNamespace(type="tool_use", name=TOOL_NAME, input=self._payload)
        return SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=1200, output_tokens=150))


def test_claude_extractor_request_shape_parsing_and_cache(tmp_path):
    generate_dataset(tmp_path / "d", n=1, seed=1)
    img = next((tmp_path / "d" / "images").glob("*.png"))
    payload = {"account_name": "Northwind Invest", "currency": "EUR", "displayed_total": 10.0,
               "positions": [{"name": "Apple Inc.", "ticker": "AAPL", "quantity": 1, "price": 10, "value": 10}]}
    client = FakeClient(payload)
    ext = ClaudeExtractor(model="test-model", client=client, cache_dir=tmp_path / "cache")

    res = ext.extract(img)
    call = client.calls[0]
    assert call["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    assert call["messages"][0]["content"][0]["type"] == "image"
    assert res.snapshot.positions[0].ticker == "AAPL" and res.input_tokens == 1200

    ext.extract(img)                                   # second call served from cache
    assert len(client.calls) == 1


def test_noisy_faults_do_not_depend_on_directory(tmp_path):
    # regression: seeding on the full path made results differ between machines and OSes
    generate_dataset(tmp_path / "a", n=20, seed=3)
    generate_dataset(tmp_path / "some" / "other" / "dir", n=20, seed=3)
    runs = []
    for d in (tmp_path / "a", tmp_path / "some" / "other" / "dir"):
        ex = load_examples(d)
        runs.append(aggregate(run_eval(ex, NoisyExtractor({str(e.image): e.truth for e in ex}))[0]))
    assert runs[0] == runs[1]
