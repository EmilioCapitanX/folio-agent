"""Account context: the user's currency setting is sent with each screenshot."""
import hashlib

import pytest

from folio import validate as V
from folio.evals.metrics import aggregate
from folio.evals.run import add_account_context, load_examples, run_eval
from folio.extractors.base import ExtractionResult
from folio.extractors.claude import PROMPTS, ClaudeExtractor, user_text
from folio.extractors.noisy import NoisyExtractor
from folio.extractors.oracle import OracleExtractor
from folio.schema import AccountContext, Position, Snapshot
from folio.synth.generate import generate_dataset


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("ctx")
    generate_dataset(d, n=120, seed=5)
    return d


class _Fake:
    def __init__(self):
        self.calls = []
        from types import SimpleNamespace
        self.messages = SimpleNamespace(parse=self._parse)

    def _parse(self, **kw):
        from types import SimpleNamespace
        self.calls.append(kw)
        snap = Snapshot(currency="MXN", positions=[Position(name="A", value=1.0)], displayed_total=1.0)
        return SimpleNamespace(parsed_output=snap, stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def test_context_is_sent_next_to_the_image_and_system_prompt_is_unchanged(tmp_path):
    generate_dataset(tmp_path / "d", n=1, seed=1)
    img = next((tmp_path / "d" / "images").glob("*.png"))
    client = _Fake()
    ext = ClaudeExtractor(model="m", client=client, cache_dir=tmp_path / "c", prompt_version="v2")
    ext.extract(img)
    ext.extract(img, context=AccountContext(currency="MXN"))
    plain, ctx = (c["messages"][0]["content"][1]["text"] for c in client.calls)
    assert "currency" not in plain and "this account's currency is MXN" in ctx
    assert client.calls[1]["system"] == PROMPTS["v2"]           # same prompt version with or without context
    assert len(client.calls) == 2                                # context answers are cached separately


def test_cache_key_without_context_is_unchanged(tmp_path):
    # existing cached answers (all runs so far) must stay valid
    ext = ClaudeExtractor(model="m", client=object(), cache_dir=tmp_path, prompt_version="v2")
    old = hashlib.sha256(b"img" + b"m" + b"v2").hexdigest()
    assert ext._cache_path(b"img").name == f"{old}.json"
    assert ext._cache_path(b"img", AccountContext(currency="EUR")).name != f"{old}.json"
    assert user_text(None) == "Extract this account screenshot."


def test_validator_flags_currency_that_disagrees_with_the_account_setting():
    s = Snapshot(currency="USD", displayed_total=None, positions=[])
    assert [i.code for i in V.check(s, expected_currency="MXN")] == ["currency_vs_account"]
    assert V.check(s, expected_currency="usd") == []


def test_add_account_context_modes(data):
    ex = load_examples(data)
    assert add_account_context(ex, "none") is ex
    correct = add_account_context(ex, "correct")
    assert all(e.context.currency == e.truth.currency and e.meta["context"] == "correct" for e in correct)
    mixed = add_account_context(ex, "mixed")
    wrong = [e for e in mixed if e.meta["context"] == "wrong"]
    assert 0.1 < len(wrong) / len(mixed) < 0.3
    assert all(e.context.currency != e.truth.currency and e.truth.needs_review for e in wrong)
    assert [e.context for e in mixed] == [e.context for e in add_account_context(ex, "mixed")]  # reproducible


class _BlindFollower:
    """Copies the account setting as the currency and never flags: the failure 'mixed' mode must expose."""

    def __init__(self, truth):
        self.truth = truth

    def extract(self, image_path, context=None):
        snap = self.truth[str(image_path)].model_copy(deep=True)
        if context:
            snap.currency = context.currency
        snap.needs_review, snap.is_partial = False, False
        return ExtractionResult(snap)


def test_mixed_mode_exposes_a_model_that_blindly_trusts_the_setting(data):
    ex = add_account_context(load_examples(data), "mixed")
    truth = {str(e.image): e.truth for e in ex}
    blind = aggregate(run_eval(ex, _BlindFollower(truth), validate=True)[0])
    assert blind["silent_error_rate"] > 0      # reading agrees with the wrong setting, so no check can fire
    oracle = aggregate(run_eval(ex, OracleExtractor(truth), validate=True)[0])
    assert oracle["exact_snapshot"] == 1.0 and oracle["silent_error_rate"] == 0.0
    assert oracle["review_recall"] == 1.0 and oracle["needless_review_rate"] == 0.0


def test_correct_context_lets_validators_catch_swapped_currencies(data):
    ex = load_examples(data)
    truth = {str(e.image): e.truth for e in ex}
    without = aggregate(run_eval(ex, NoisyExtractor(truth), validate=True)[0])
    with_ctx = aggregate(run_eval(add_account_context(ex, "correct"), NoisyExtractor(truth), validate=True)[0])
    assert with_ctx["silent_error_rate"] < without["silent_error_rate"]


def test_wrong_settings_are_only_chosen_where_the_screen_can_contradict_them(data):
    # regression: on a bare-'$' screen a wrong USD<->MXN setting is undetectable (the extractor is told '$' means the
    # account's currency), yet the eval counted the spec-following answer as a silent error
    from folio.numbers import SYMBOLS

    wrong = [e for e in add_account_context(load_examples(data), "mixed") if e.meta["context"] == "wrong"]
    bare = [e for e in wrong if SYMBOLS.get((e.meta["locale"], e.truth.currency)) == "$"]
    assert bare and all(e.context.currency == "EUR" for e in bare)
