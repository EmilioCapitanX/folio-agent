import json
from pathlib import Path
from types import SimpleNamespace

from folio.evals.run import load_examples, run_eval
from folio.evals.metrics import aggregate
from folio.extractors.claude import ClaudeExtractor
from folio.extractors.noisy import NoisyExtractor
from folio.extractors.oracle import OracleExtractor
from folio.schema import Snapshot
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
        self.messages = SimpleNamespace(parse=self._parse)
        self._payload = payload
        self.stop_reason = "end_turn"

    def _parse(self, **kw):
        self.calls.append(kw)
        parsed = kw["output_format"].model_validate(self._payload) if self.stop_reason == "end_turn" else None
        return SimpleNamespace(parsed_output=parsed, stop_reason=self.stop_reason,
                               usage=SimpleNamespace(input_tokens=1200, output_tokens=150))


def test_claude_extractor_request_shape_parsing_and_cache(tmp_path):
    generate_dataset(tmp_path / "d", n=1, seed=1)
    img = next((tmp_path / "d" / "images").glob("*.png"))
    payload = {"account_name": "Northwind Invest", "currency": "EUR", "displayed_total": 10.0,
               "positions": [{"name": "Apple Inc.", "ticker": "AAPL", "quantity": 1, "price": 10, "value": 10}]}
    client = FakeClient(payload)
    ext = ClaudeExtractor(model="test-model", client=client, cache_dir=tmp_path / "cache")

    res = ext.extract(img)
    call = client.calls[0]
    assert "tool_choice" not in call                    # forced tool use is rejected by current models
    assert call["output_format"] is Snapshot
    assert call["messages"][0]["content"][0]["type"] == "image"
    assert res.snapshot.positions[0].ticker == "AAPL" and res.input_tokens == 1200

    ext.extract(img)                                   # second call served from cache
    assert len(client.calls) == 1


def test_claude_extractor_refusal_is_a_failure_not_a_guess(tmp_path):
    generate_dataset(tmp_path / "d", n=1, seed=1)
    img = next((tmp_path / "d" / "images").glob("*.png"))
    client = FakeClient({})
    client.stop_reason = "refusal"
    ext = ClaudeExtractor(model="test-model", client=client, cache_dir=tmp_path / "cache")
    try:
        ext.extract(img)
        assert False, "should raise"
    except RuntimeError:
        pass
    assert not list((tmp_path / "cache").glob("*.json"))  # failures are never cached


def test_noisy_faults_do_not_depend_on_directory(tmp_path):
    # regression: seeding on the full path made results differ between machines and OSes
    generate_dataset(tmp_path / "a", n=20, seed=3)
    generate_dataset(tmp_path / "some" / "other" / "dir", n=20, seed=3)
    runs = []
    for d in (tmp_path / "a", tmp_path / "some" / "other" / "dir"):
        ex = load_examples(d)
        runs.append(aggregate(run_eval(ex, NoisyExtractor({str(e.image): e.truth for e in ex}))[0]))
    assert runs[0] == runs[1]


def test_reports_are_written_as_utf8(tmp_path, monkeypatch):
    # regression: on Windows reports were written in cp1252 and could not be read back as UTF-8
    import sys
    from folio.evals import run as R

    generate_dataset(tmp_path / "d", n=12, seed=2)
    monkeypatch.setattr(sys, "argv", ["run", "--data", str(tmp_path / "d"), "--extractor", "oracle", "--out", str(tmp_path / "r")])
    R.main()
    for f in ("report.json", "report.md", "predictions.jsonl"):
        (tmp_path / "r" / f).read_bytes().decode("utf-8")
    assert any(ord(c) > 127 for c in (tmp_path / "r" / "predictions.jsonl").read_text(encoding="utf-8"))


def test_prompt_versions_are_selectable_and_cached_separately(tmp_path):
    import pytest
    from folio.extractors.claude import PROMPTS

    generate_dataset(tmp_path / "d", n=1, seed=1)
    img = next((tmp_path / "d" / "images").glob("*.png"))
    payload = {"account_name": "X", "currency": "EUR", "displayed_total": None, "positions": []}
    client = FakeClient(payload)
    for v in ("v1", "v2"):
        ClaudeExtractor(model="m", client=client, cache_dir=tmp_path / "c", prompt_version=v).extract(img)
    assert [c["system"] for c in client.calls] == [PROMPTS["v1"], PROMPTS["v2"]]  # v2 did not hit v1's cache
    with pytest.raises(ValueError):
        ClaudeExtractor(model="m", client=client, prompt_version="v9")


class _BrokenExtractor:
    name = "broken"

    def extract(self, image_path):
        raise TypeError("Could not resolve authentication method")


def test_run_aborts_when_every_extraction_fails_the_same_way(tmp_path):
    # regression: a run with no API key "failed" all 60 screenshots and reported 0% silent errors
    import pytest
    from folio.evals.run import RunAborted

    generate_dataset(tmp_path, n=5, seed=1)
    with pytest.raises(RunAborted, match="authentication"):
        run_eval(load_examples(tmp_path), _BrokenExtractor())


def test_report_warns_about_failures(tmp_path):
    from folio.evals.run import to_markdown

    generate_dataset(tmp_path, n=2, seed=1)
    rows, _ = run_eval(load_examples(tmp_path), _BrokenExtractor(), abort_after=0)
    md = to_markdown("broken", aggregate(rows), {}, rows)
    assert "Warning: 2 of 2 extractions failed" in md


def test_evals_default_to_haiku_and_the_app_to_opus(monkeypatch):
    # regression: FOLIO_MODEL left at Haiku made runs saved as "opus" silently use Haiku
    import importlib
    import folio.extractors.claude as C
    from folio.evals.run import EVAL_MODEL, eval_model

    monkeypatch.delenv("FOLIO_MODEL", raising=False)
    monkeypatch.delenv("FOLIO_EVAL_MODEL", raising=False)
    assert importlib.reload(C).DEFAULT_MODEL == "claude-opus-5-5"       # production
    assert eval_model(None) == EVAL_MODEL == "claude-haiku-5-5"          # evals
    monkeypatch.setenv("FOLIO_MODEL", "claude-sonnet-5-5")
    assert eval_model(None) == "claude-haiku-5-5"                        # the app setting doesn't leak into evals
    monkeypatch.setenv("FOLIO_EVAL_MODEL", "claude-sonnet-5-5")
    assert eval_model(None) == "claude-sonnet-5-5"
    assert eval_model("claude-opus-5-5") == "claude-opus-5-5"            # --model wins
    monkeypatch.delenv("FOLIO_MODEL")
    importlib.reload(C)
