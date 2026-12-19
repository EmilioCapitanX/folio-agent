# folio-agent

An agent that turns **phone screenshots and short text updates** from several bank, broker and crypto apps into one portfolio view, and tells you when it isn't sure.

> Status: **foundation.** Schema, synthetic screenshot generator, eval harness and deterministic validators are done and tested. The Claude baseline has not been run yet, so there are no model results below. Later steps: text updates, review flow, serverless endpoint, PWA integration.

## The problem

I hold money in five apps across two countries (Spain and Mexico). Some have no API, so every update means manual entry. Screenshots are the lowest-friction input, but reading them is error-prone in ways that matter for money:

- number formats differ by app language (`1,234.56` vs `1.234,56` vs `1 234,56`), and a misread silently changes a value by 1000x
- `$` can mean USD or MXN
- scrolled lists hide rows, so the visible rows no longer add up to the total
- daily-change percentages sit next to the numbers that matter

A wrong number that looks right is worse than no number. So the design goal is not only accuracy but **knowing when to ask**.

## Design

| Input | Meaning | Behaviour |
|---|---|---|
| Screenshot | Snapshot of one account | Extract, validate, diff against stored state, replace on approval |
| Text (planned) | A change ("bought 5 VOO at 480") | Parse to a transaction, apply to last known state, confirm |

Rules: a screenshot overrides stale state; anything low-confidence or failing a check goes to human review; numbers in answers are computed in code, never by the LLM.

## Evals

Real financial screenshots can't be published, so `folio.synth` renders **fictional** apps (made-up brands, no real UIs) with exact ground truth, randomizing layout (list/cards/table), theme, language (en/es/fr), number format, currency, cut-off lists and hidden totals.

Headline metrics (`src/folio/evals/metrics.py`):

- **exact_snapshot**: every field of a screenshot correct
- **silent_error_rate**: wrong *and* not flagged for review. The safety metric.
- **review_recall**: does it flag the screenshots that need a human (cut-off lists)?
- **needless_review_rate**: of extractions that were fully correct, how many were flagged anyway? Each one costs the user a tap.
- position precision/recall/F1, per-field accuracy, tokens and latency, sliced by locale, layout, theme and account type

Why not just F1: a deliberately flawed extractor in `extractors/noisy.py` (drops rows, misreads separators, swaps currency, never flags) scores **99.0% position F1** on the 60-image seed-7 set but only **66.7% exact snapshots and a 33.3% silent-error rate**. Row-level F1 hides snapshot-level failures, which is why exact and silent-error are the headline numbers. That run validates the harness, not any model.

| Extractor | exact | silent errors | review recall | Notes |
|---|---|---|---|---|
| oracle (ground truth) | 100% | 0% | 100% | harness self-check |
| noisy (injected faults) | 66.7% | 33.3% | 0% | harness self-check |
| noisy + validators | 66.7% | 5.0% | 100% | 0% of correct extractions flagged |
| Claude baseline | pending | pending | pending | `--extractor claude` |

## Validators

The model is asked to flag its own doubts, but a *confident* misread is the failure that matters. `src/folio/validate.py` runs deterministic checks that the screenshot's own arithmetic must satisfy, and flags (never edits) anything that fails:

| Check | Catches |
|---|---|
| quantity × price ≈ value | decimal/thousands separator misreads (`1.234,56` read as `1.23456`) |
| rows sum to the displayed total | dropped rows, and cut-off lists the extractor didn't notice |
| rows don't exceed the total on a cut-off list | hallucinated or duplicated rows |
| currency is present and ISO 4217 | unread or raw-symbol currencies (`$`) |
| currency and total vs the previous import | `$` read as USD instead of MXN (~17-20x), 1000x jumps |
| duplicate rows / identical to previous import | double counting, the same screenshot sent twice |
| row confidence ≥ 0.8, no negative amounts | low-confidence reads |

On the noisy extractor they cut silent errors from **33.3% to 5.0%** and catch every cut-off list, without flagging any correct extraction (a test asserts they never fire on ground truth). The remaining 5% are all swapped currencies with consistent arithmetic: the only signal is history, which the synthetic set doesn't have, so the previous-import checks are tested on their own instead.

```bash
python -m folio.evals.run --data data/synth --extractor noisy --validate   # report includes a before/after table
```

## Quickstart

```bash
pip install -e ".[dev,claude]"
pytest -q
python -m folio.synth.generate --out data/synth --n 60 --seed 7
python -m folio.evals.run --data data/synth --extractor oracle --out reports/oracle
export ANTHROPIC_API_KEY=...        # never commit this
python -m folio.evals.run --data data/synth --extractor claude --limit 5   # check cost first
python -m folio.evals.run --data data/synth --extractor claude --validate --out reports/claude_v1
```

Claude responses are cached by (image, model, prompt version), so re-scoring is free. Bump `PROMPT_VERSION` when you change the prompt.

## Limitations (v1)

- One display currency per account; mixed-currency holdings are not modelled yet.
- Synthetic screens are cleaner than real apps. Plan: a small **private** set of redacted real screenshots as a reality check, never published.
- Validators that compare against history (currency change, total jump, duplicate import) need the previous snapshot of the same account; the eval set has no history, so they are covered by unit tests only.
- Ground truth tolerates extracting a half-visible row but does not require it.

## Privacy

No real balances, account numbers or keys belong in this repo. `data/`, `reports/`, `.cache/` and `.env` are git-ignored.
