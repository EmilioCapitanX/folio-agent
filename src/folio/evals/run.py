"""Run an extractor over a synthetic dataset and write report.json / report.md / predictions.jsonl.

    python -m folio.evals.run --data data/synth --extractor claude --out reports/claude_v1
    python -m folio.evals.run --data data/synth --extractor oracle      # harness self-check, no API needed
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from .. import validate as V
from ..schema import Snapshot
from .metrics import aggregate, score_example, slice_report


@dataclass
class Example:
    id: str
    image: Path
    truth: Snapshot
    meta: dict


def load_examples(data_dir: str | Path) -> list[Example]:
    d = Path(data_dir)
    out = []
    for line in open(d / "labels.jsonl", encoding="utf-8"):
        r = json.loads(line)
        out.append(Example(r["id"], d / r["image"], Snapshot.model_validate(r["truth"]), r["meta"]))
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
        from ..extractors.claude import DEFAULT_MODEL, PROMPT_VERSION, ClaudeExtractor
        return ClaudeExtractor(model=model or DEFAULT_MODEL, prompt_version=prompt or PROMPT_VERSION)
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
            res = extractor.extract(e.image)
            pred, usage = res.snapshot, {"in": res.input_tokens, "out": res.output_tokens, "lat": res.latency_s}
            err = None
        except Exception as ex:  # a crash is a failure, and failures are routed to review, not hidden
            pred, err = None, f"{type(ex).__name__}: {ex}"
        raw = score_example(e.truth, pred, e.meta, usage)
        issues = []
        if validate and pred is not None:
            pred, issues = V.apply(pred)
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
    ap.add_argument("--model", default=None)
    ap.add_argument("--prompt", default=None, help="claude prompt version (v1, v2); default FOLIO_PROMPT or v2")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--validate", action="store_true", help="run folio.validate on each prediction before scoring")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    examples = load_examples(a.data)[: a.limit]
    extractor = build_extractor(a.extractor, examples, a.model, a.prompt)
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
