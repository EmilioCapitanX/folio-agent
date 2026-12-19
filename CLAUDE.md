# CLAUDE.md: handoff notes for folio-agent

## Why this repo exists
Public portfolio project showing Applied-AI skills (agents, tool use, evals, architecture trade-offs). The user will link it from their CV when applying to Anthropic's Associate Applied AI program (deadline Jan 3, 2027), so **finish small and clean rather than broad**.

It is also the engine for the user's personal multi-account wealth dashboard, an existing standalone HTML/PWA that lives in a separate, private codebase (not in this repo). Real balances, account numbers and keys must never enter this repo.

## What it does
Ingests **screenshots** (full snapshot of one account, replaces state on approval) and, later, **short text updates** ("bought 5 VOO at 480", applied as transactions) from bank, broker and crypto apps with no API. Anything low-confidence or failing a check goes to human review. Numbers in answers are computed in code, never by the LLM.

## Current state
Done and tested (`pytest -q`, 37 passing):
- `schema.py`: Position, Snapshot, Transaction (one display currency per account in v1)
- `numbers.py`: locale-aware format/parse (en_US, es_MX, es_ES, fr_FR) with strict digit grouping
- `synth/generate.py`: fictional-app screenshot generator with exact ground truth (list/cards/table, light/dark, en/es/fr, cut-off lists, hidden totals, distractor change %)
- `evals/`: metrics + runner; headline metrics are exact_snapshot and silent_error_rate (wrong AND not flagged)
- `extractors/`: oracle, noisy (harness self-checks) and claude (vision + forced tool call, disk cache)
- `validate.py`: row math, total reconciliation, currency, previous-import checks (currency change, total jump, duplicate), duplicate rows, low confidence. Flags only, never edits numbers. `--validate` on the eval runner reports before/after. Noisy: 33.3% -> 5.0% silent errors, 0 false flags on ground truth.

**Not done:** the Claude baseline has NOT been run (no API key was available while building). README results for it are "pending". Never fabricate results.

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
1. Run the Claude baseline (start with `--limit 5`), read failures by slice (locale, layout, partial), iterate the prompt, bump `PROMPT_VERSION`, keep before/after numbers for the README.
2. ~~Validators~~ done. Possible follow-up: synthetic account history so previous-import checks are measured in the eval, not just unit-tested.
3. Text-update parser (Transaction) plus snapshot-vs-delta conflict handling: a later screenshot overrides state and shows a diff.
4. Query tools (allocation, currency exposure, changes over time) computed in code.
5. Thin serverless endpoint on Vercel that holds the API key (the PWA must never contain it) and a mobile review screen.
6. Optional: a small private set of redacted real screenshots as a reality check, never committed.

## Conventions and constraints
- Synthetic data only in the repo. `data/`, `reports/`, `.cache/`, `.env` stay git-ignored.
- Write the README honestly, including failure analysis and limitations.
- Add a test for every bug found (the number-grouping and noisy-extractor bugs were both caught by tests; the noisy extractor's path-dependent seeding was fixed with a regression test).
- Verify the default model string in `extractors/claude.py` (`FOLIO_MODEL` overrides it).
- Known v1 limits: single currency per account; synthetic screens are cleaner than real apps.
