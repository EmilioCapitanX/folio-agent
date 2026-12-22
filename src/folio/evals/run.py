"""Run an extractor over a synthetic dataset and write report.json / report.md / predictions.jsonl.

    python -m folio.evals.run --data data/synth --extractor claude --out reports/claude_v1
    python -m folio.evals.run --data data/synth --extractor oracle      # harness self-check, no API needed
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .. import validate as V
from ..numbers import SYMBOLS
from ..schema import AccountContext, Snapshot
from .metrics import aggregate, score_example, slice_report


@dataclass
class Example:
    id: str
    image: Path
    truth: Snapshot
    meta: dict
    context: AccountContext | None = None


def load_examples(data_dir: str | Path) -> list[Example]:
    d = Path(data_dir)
    out = []
    for line in open(d / "labels.jsonl", encoding="utf-8"):
        r = json.loads(line)
        out.append(Example(r["id"], d / r["image"], Snapshot.model_validate(r["truth"]), r["meta"]))
    return out


CURRENCIES = ("USD", "EUR", "MXN")

# Evals default to the cheapest model so they can be rerun freely (~$0.04 per 60 screenshots vs ~$1.40 on Opus).
# Choose another with --model or FOLIO_EVAL_MODEL. FOLIO_MODEL (the app's setting) is deliberately ignored here:
# a leftover FOLIO_MODEL once made runs saved as "opus" silently use Haiku.
EVAL_MODEL = "claude-haiku-5-5"


def eval_model(cli_model: str | None) -> str:
    return cli_model or os.environ.get("FOLIO_EVAL_MODEL") or EVAL_MODEL


def add_account_context(examples: list[Example], mode: str, wrong_share: float = 0.2) -> list[Example]:
    """Attach the account currency a user would have set.

    correct: every account is set to its true currency.
    mixed:   about `wrong_share` of accounts (chosen by id, so reproducible) are set to a WRONG currency. The right
             answer is then the currency on screen, flagged for review: a model that copies the setting would agree
             with it, so the validator could not notice, and that is exactly the silent error this mode measures.

    A wrong setting is only chosen where the screen can contradict it. A bare '$' cannot tell USD from MXN, and the
    extractor is told that a bare '$' means the account's currency, so a wrong USD<->MXN setting there is undetectable
    by design: those screens get a non-dollar wrong setting (EUR) instead. (The first version swapped USD and MXN on
    bare-'$' screens and counted the model's spec-following answer as a silent error.)"""
    if mode == "none":
        return examples
    out = []
    for e in examples:
        h = int(hashlib.sha256(e.id.encode()).hexdigest(), 16)
        wrong = mode == "mixed" and (h % 1000) / 1000 < wrong_share
        truth, meta = e.truth, dict(e.meta, context="wrong" if wrong else "correct")
        cur = (truth.currency or "").upper()
        if wrong:
            if SYMBOLS.get((e.meta.get("locale"), cur), cur) == "$":
                cur = "EUR"
            else:
                others = [c for c in CURRENCIES if c != cur]
                cur = others[(h // 1000) % len(others)]
            truth = truth.model_copy(update={"needs_review": True,
                                             "review_reasons": truth.review_reasons + ["account setting disagrees with screen"]})
        out.append(Example(e.id, e.image, truth, meta, AccountContext(account_name=truth.account_name, currency=cur)))
    return out


def build_extractor(name: str, examples: list[Example], model: str | None, prompt: str | None = None):
    truth = {str(e.image): e.truth for e in examples}
    if name == "oracle":
        from ..extractors.oracle import OracleExtractor
        return OracleExtractor(truth)
    if name == "noisy":
        from ..extractors.noisy import NoisyExtractor
        return NoisyExtractor(truth)
    if name == "claude":
        from ..extractors.claude import PROMPT_VERSION, ClaudeExtractor
        return ClaudeExtractor(model=eval_model(model), prompt_version=prompt or PROMPT_VERSION)
    raise SystemExit(f"unknown extractor {name}")


class RunAborted(RuntimeError):
    pass


def run_eval(examples: list[Example], extractor, validate: bool = False, abort_after: int = 3) -> tuple[list[dict], list[dict]]:
    """Score each example. With validate=True the validated prediction is scored, and the raw
    (pre-validator) silent-error and review flags are kept so reports can show the validators' effect.

    If the first `abort_after` examples all fail with the same error (missing API key, bad model name), the run
    stops: a report where every screenshot "failed and was sent to review" would otherwise look perfectly safe."""
    rows, preds = [], []
    for e in examples:
        usage = None
        try:
            res = extractor.extract(e.image, context=e.context) if e.context else extractor.extract(e.image)
            pred, usage = res.snapshot, {"in": res.input_tokens, "out": res.output_tokens, "lat": res.latency_s}
            err = None
        except Exception as ex:  # a crash is a failure, and failures are routed to review, not hidden
            pred, err = None, f"{type(ex).__name__}: {ex}"
        raw = score_example(e.truth, pred, e.meta, usage)
        issues = []
        if validate and pred is not None:
            pred, issues = V.apply(pred, expected_currency=e.context.currency if e.context else None)
            row = score_example(e.truth, pred, e.meta, usage)
        else:
            row = raw
        row.update(id=e.id, error=err, silent_error_raw=raw["silent_error"], pred_review_raw=raw["pred_review"],
                   issues=sorted({i.code for i in issues}))
        rows.append(row)
        if abort_after and len(rows) == abort_after and min(len(examples), abort_after) == abort_after:
            errs = {r["error"] for r in rows}
            if len(errs) == 1 and None not in errs:
                raise RunAborted(f"first {abort_after} screenshots all failed with: {errs.pop()}")
        preds.append({"id": e.id, "prediction": pred.model_dump() if pred else None, "error": err})
    return rows, preds


def to_markdown(name: str, agg: dict, slices: dict, rows: list[dict]) -> str:
    pct = lambda v: "n/a" if v is None else f"{v * 100:.1f}%"  # noqa: E731
    L = [f"# Eval report: {name}", "", f"Screenshots: **{agg['n']}**", ""]
    if agg["failures"]:
        L += [f"> **Warning: {agg['failures']} of {agg['n']} extractions failed** (see `error` in predictions.jsonl). "
              "Failures count as flagged for review, so safety metrics overstate a broken run.", ""]
    L += [ "| Metric | Value |", "|---|---|"]
    for k in ("exact_snapshot", "position_precision", "position_recall", "position_f1", "quantity_acc", "price_acc",
              "value_acc", "currency_acc", "total_acc", "silent_error_rate", "review_recall", "false_alarm_rate", "needless_review_rate"):
        L.append(f"| {k} | {pct(agg[k])} |")
    L += [f"| extraction failures | {agg['failures']} |", f"| tokens in / out | {agg['in_tokens']} / {agg['out_tokens']} |",
          f"| mean latency (s) | {agg['mean_latency_s']} |", ""]
    for key, groups in slices.items():
        L += [f"## By {key}", "", "| group | n | exact | position F1 | silent errors |", "|---|---|---|---|---|"]
        for g, m in groups.items():
            L.append(f"| {g} | {m['n']} | {pct(m['exact_snapshot'])} | {pct(m['position_f1'])} | {pct(m['silent_error_rate'])} |")
        L.append("")
    if "silent_error_rate_raw" in agg and agg["silent_error_rate_raw"] != agg["silent_error_rate"]:
        L += ["## Validators", "", "| | silent errors | review recall | correct but flagged |", "|---|---|---|---|",
              f"| extractor alone | {pct(agg['silent_error_rate_raw'])} | {pct(agg['review_recall_raw'])} | {pct(agg['needless_review_rate_raw'])} |",
              f"| + validators | {pct(agg['silent_error_rate'])} | {pct(agg['review_recall'])} | {pct(agg['needless_review_rate'])} |", ""]
        hits: dict = {}
        for r in rows:
            for c in r.get("issues", []):
                hits[c] = hits.get(c, 0) + 1
        if hits:
            L += ["Checks fired (screenshots): " + ", ".join(f"{c} {n}" for c, n in sorted(hits.items())), ""]
    bad = [r["id"] for r in rows if not r["perfect"]]
    L += ["## Not perfect", "", ", ".join(bad) if bad else "none", ""]
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data/synth")
    ap.add_argument("--extractor", choices=["oracle", "noisy", "claude"], default="oracle")
    ap.add_argument("--model", default=None,
                    help=f"claude model; default FOLIO_EVAL_MODEL or {EVAL_MODEL} (the app itself defaults to Opus)")
    ap.add_argument("--prompt", default=None, help="claude prompt version (v1, v2); default FOLIO_PROMPT or v2")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--account-context", choices=["none", "correct", "mixed"], default="none",
                    help="send the account's currency with each screenshot; mixed = ~20%% of settings are wrong")
    ap.add_argument("--validate", action="store_true", help="run folio.validate on each prediction before scoring")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    examples = add_account_context(load_examples(a.data)[: a.limit], a.account_context)
    extractor = build_extractor(a.extractor, examples, a.model, a.prompt)
    if a.extractor == "claude":
        print(f"model: {extractor.model} | prompt: {extractor.prompt_version} | screenshots: {len(examples)}", file=sys.stderr)
    try:
        rows, preds = run_eval(examples, extractor, validate=a.validate)
    except RunAborted as e:
        raise SystemExit(f"Aborted, no report written: {e}\n"
                         "If this is an authentication error, set ANTHROPIC_API_KEY in this terminal first.")
    agg = aggregate(rows)
    slices = slice_report(rows, [e.meta for e in examples])
    label = a.extractor
    if a.extractor == "claude":
        label += f" {extractor.model} prompt {extractor.prompt_version}"
    if a.account_context != "none":
        label += f" + account context ({a.account_context})"
    md = to_markdown(label + (" + validators" if a.validate else ""), agg, slices, rows)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(json.dumps({"aggregate": agg, "slices": slices, "rows": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
        (out / "report.md").write_text(md, encoding="utf-8")
        (out / "predictions.jsonl").write_text("\n".join(json.dumps(p, ensure_ascii=False) for p in preds), encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
