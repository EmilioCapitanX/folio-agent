# CLAUDE.md: handoff notes for folio-agent

## Why this repo exists
Public portfolio project showing Applied-AI skills (agents, tool use, evals, architecture trade-offs). The user will link it from their CV when applying to Anthropic's Associate Applied AI program (deadline Jan 3, 2027), so **finish small and clean rather than broad**.

It is also the engine for the user's personal multi-account wealth dashboard, an existing standalone HTML/PWA that lives in a separate, private codebase (not in this repo). Real balances, account numbers and keys must never enter this repo.

## What it does
Ingests **screenshots** (full snapshot of one account, replaces state on approval) and, later, **short text updates** ("bought 5 VOO at 480", applied as transactions) from bank, broker and crypto apps with no API. Anything low-confidence or failing a check goes to human review. Numbers in answers are computed in code, never by the LLM.

## Current state
Done and tested (`pytest -q`, 74 passing):
- `schema.py`: Position, Snapshot, Transaction (one display currency per account in v1)
- `numbers.py`: locale-aware format/parse (en_US, es_MX, es_ES, fr_FR) with strict digit grouping
- `synth/generate.py`: fictional-app screenshot generator with exact ground truth (list/cards/table, light/dark, en/es/fr, cut-off lists, hidden totals, distractor change %)
- `synth/generate.py --difficulty hard`: varied designs (header style, 5 fonts filtered by glyph coverage, radius, accent, labels), decoy amounts (P/L, invested, per-row money P/L, promos), notifications, downscaled JPEG. Easy output byte-identical (tested); hard labels don't depend on installed fonts. Hard dev = seed 9 (`data/synth_hard`), hard test = seed 10 (`data/synth_hard_test`). First hard dev run (v2): 96.7% exact, 0% silent; misses were 2 generator bugs (fixed: table overlap guard, all-or-none list prices), 1 model naming slip (masked digits in name), 3 needless '$ = MXN?' flags (design fix: pass known account currency). Rerun after fixes: 98.3% exact, 0% silent, 6.1% needless (only img_0005 naming slip and 3 '$' flags left). Hard test model comparison (v2 + validators): Opus 100%/0% silent/2.3% needless/$22.73 per 1k; Sonnet 100%/0%/4.7%/$10.30; Haiku 95%/0%/14.6%/$0.64 (one Haiku value misread caught only because the list was cut off: no validator covers a list-layout value with no price on a complete screen with a hidden or unchecked total). Account context done (`--account-context none|correct|mixed`, `AccountContext` in schema, `currency_vs_account` validator, context in the user turn, cache key unchanged without context). Haiku + correct context: 96.7% exact, needless 14.6% -> 2.3%. Mixed mode fixed after the first run (wrong settings only where the screen can contradict them; bare-'$' USD<->MXN is undetectable by design). Haiku mixed rerun: 2 REAL silent errors: bare-'$' screens with a wrong EUR setting were read as EUR, because CONTEXT_TEMPLATE says a bare '$' means the account's currency even when that is EUR. Fixed: CONTEXT_TEMPLATE reworded; `Snapshot.currency_symbol` (as printed) + `currency_vs_symbol` validator (`numbers.currencies_for_symbol`); `SCHEMA_VERSION` in the Claude cache key (bump it whenever Snapshot fields change). Labels regenerated with symbols (images identical). Haiku after fix: correct 98.3% exact/0% silent/4.7% needless; mixed 98.3%/0% silent/8 of 8 wrong settings caught (symbol validator never needed: backstop). **Pending (optional):** Opus with context before go-live (`--model claude-opus-5-5`); a check for value-only rows on complete screens. Opus context runs deferred by the user. (A stale FOLIO_MODEL once mislabelled 'opus' runs; evals now ignore it.) Possible next: a check for the uncovered case (value-only rows on a complete screen: total tolerance 0.1% hides small misreads).
- `evals/`: metrics + runner; headline metrics are exact_snapshot and silent_error_rate (wrong AND not flagged)
- `extractors/`: oracle, noisy (harness self-checks) and claude (vision + structured outputs via `messages.parse(output_format=Snapshot)`, disk cache; current models reject forced `tool_choice`)
- `validate.py`: row math, total reconciliation, currency, previous-import checks (currency change, total jump, duplicate), duplicate rows, low confidence. Flags only, never edits numbers. `--validate` on the eval runner reports before/after. Noisy: 33.3% -> 6.7% silent errors, 0 false flags on ground truth.

**Claude baseline:** v1 on pre-fix data: 98.3% exact, 0% silent (README has the failure analysis). Its misses exposed more harness bugs, now fixed: list labels expected an unseen price; Windows font drew '€' as boxes; Mexican stocks priced at peso levels as USD; 'partial' lists whose extra row was fully readable. Prompt v2 (`--prompt v2`, default) written from those failures. Dev set = seed 7 (`data/synth`), held-out test set = seed 8 (`data/synth_test`): report v1 vs v2 on the TEST set. Held-out results: v1 and v2 both 100% exact, 0% silent, 100% review recall; v2 one needless flag. The eval is saturated: next is a harder, more varied set (design styles, distractor money figures, image noise) Hard set built and measured (above). Never fabricate results.

**README (rewritten for CV readers, commit 7ec4c3a):** the audience is hiring reviewers. Order: hook (silent errors as the question) -> easy + hard sample images (`docs/samples/table_light.png`, `docs/samples/hard_decoys.png` = `data/synth_hard/images/img_0010.png`) -> "Results at a glance" (hard held-out table: Opus, Sonnet, Haiku, Haiku + account currency 98.3%/0%/4.7%/3.8 s/$0.72 per 1k) -> "What I learned" (5 lessons) -> How it works -> Run it -> Limitations -> Privacy -> collapsed `<details>` "Lab notebook" with the chronology, failure tables and the bug list. Keep it short; detail goes in the lab notebook.

## Commands
```bash
pip install -e ".[dev,claude]"
pytest -q
python -m folio.synth.generate --out data/synth --n 60 --seed 7
python -m folio.evals.run --data data/synth --extractor oracle --out reports/oracle
export ANTHROPIC_API_KEY=...   # never commit
python -m folio.evals.run --data data/synth --extractor claude --limit 5   # check cost first
```

## Next steps, in order
1. ~~v1/v2 on dev and test sets, harder set, model comparison, account context, README pass~~ done. New prompt = new entry in `PROMPTS` in `extractors/claude.py`, never edit an old one. Optional before go-live: Opus with account context; a check for value-only rows on complete screens.
2. ~~Validators~~ done. Possible follow-up: synthetic account history so previous-import checks are measured in the eval, not just unit-tested.
3. Text-update parser (Transaction) plus snapshot-vs-delta conflict handling: a later screenshot overrides state and shows a diff.
4. Query tools (allocation, currency exposure, changes over time) computed in code.
5. Thin serverless endpoint on Vercel that holds the API key (the PWA must never contain it) and a mobile review screen.
6. Optional: a small private set of redacted real screenshots as a reality check, never committed.

## Conventions and constraints
- Synthetic data only in the repo. `data/`, `reports/`, `.cache/`, `.env` stay git-ignored.
- Write the README honestly, including failure analysis and limitations. Check every number against `reports/*/report.json` before writing it (cost = in_tokens and out_tokens at list prices). Only held-out results go in the top table; new results also update "What I learned"/Limitations if they change them, and their story goes in the Lab notebook.
- Add a test for every bug found (the number-grouping and noisy-extractor bugs were both caught by tests; the noisy extractor's path-dependent seeding was fixed with a regression test).
- Models: production default `PRODUCTION_MODEL = claude-opus-5-5` in `extractors/claude.py` (`FOLIO_MODEL` overrides, app only). Evals default to `EVAL_MODEL = claude-haiku-5-5` in `evals/run.py` (`--model` > `FOLIO_EVAL_MODEL` > Haiku); evals ignore `FOLIO_MODEL` on purpose. The user wants comparisons on Haiku for now to keep cost down.
- Known v1 limits: single currency per account; synthetic screens are cleaner than real apps.
