# folio-agent

An agent that turns **phone screenshots and short text updates** from several bank, broker and crypto apps into one portfolio view, and tells you when it isn't sure.

> Status: **foundation.** Schema, synthetic screenshot generator, eval harness and deterministic validators are done and tested. First Claude baseline: 98.3% exact snapshots and 0 silent errors on 60 synthetic screenshots (see failure analysis). Later steps: text updates, review flow, serverless endpoint, PWA integration.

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
| noisy + validators | 66.7% | 6.7% | 90.9% | 0% of correct extractions flagged |
| Claude Opus 5.5 + validators (prompt v1, pre-fix dev data) | 98.3% | 0% | 90.9% | 60 screenshots, ~$1.38, 4.9 s each; see failure analysis |
| Claude Opus 5.5 + validators, prompt v1, **held-out test set** | 100% | 0% | 100% | 60 unseen screenshots, ~$1.33, 4.7 s each |
| Claude Opus 5.5 + validators, prompt v2, **held-out test set** | 100% | 0% | 100% | 1 correct answer flagged (2.2%), ~$1.34, 4.4 s each |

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

On the noisy extractor they cut silent errors from **33.3% to 6.7%** and catch 10 of 11 cut-off lists (the miss has a hidden total, so there is nothing to add up), without flagging any correct extraction (a test asserts they never fire on ground truth). What gets through: three swapped currencies with consistent arithmetic (the only signal is history, which the synthetic set doesn't have, so the previous-import checks are unit-tested instead), and one 1000x value misread on a list screen with a hidden total, where the screen shows neither a unit price nor a total to check against.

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

**Models:** evals default to Claude Haiku 5.5 (about $0.04 per 60 screenshots) so they can be rerun freely; pick another with `--model claude-opus-5-5` or `FOLIO_EVAL_MODEL`. The app itself defaults to Claude Opus 5.5, the most accurate in the comparison above (`FOLIO_MODEL` overrides it for the app only). Each run prints the model it uses.

Claude responses are cached by (image, model, prompt version, account context), so re-scoring is free. Bump `PROMPT_VERSION` when you change the prompt.

## Claude baseline: failure analysis

`claude-opus-5-5`, prompt v1, 60 screenshots, with validators. Every miss was read by hand:

| Screenshot | What happened | Whose fault |
|---|---|---|
| img_0042 (en_US bank, `$`) | Left currency empty and flagged it ("bank name could indicate MXN") | Model, over-cautious; caught, not silent |
| img_0036 (cut-off cards) | Read all 6 rows and said "complete"; label said "needs review" | Label: the cut row was fully readable and the rows add up to the total |
| img_0016, 0022, 0030 | Flagged Mexican stocks priced in EUR/USD as "looks like an MXN price" | Generator: those price ranges are MXN levels used as USD. The model's world knowledge caught a data bug |
| img_0040 (es_MX bank, `$`) | Guessed MXN correctly, flagged the `$` as ambiguous | Reasonable caution |

Both data bugs are fixed (with regression tests) and prompt v2 answers the two model-side findings. Because v2 was written after reading these 60 failures, it is compared with v1 on a **held-out set** generated with a different seed, so the tuning can't simply memorise the dev set:

```bash
python -m folio.synth.generate --out data/synth_test --n 60 --seed 8      # held-out test set
python -m folio.evals.run --data data/synth_test --extractor claude --prompt v1 --validate --out reports/test_v1
python -m folio.evals.run --data data/synth_test --extractor claude --prompt v2 --validate --out reports/test_v2
```

### v1 vs v2 on the held-out set: no measurable difference

Both prompts got every one of the 60 unseen screenshots exactly right. v2's only visible effect is one extra flag: it guessed MXN correctly for a bare `$` in a Mexican-Spanish app but asked for confirmation, as its "best guess and flag if unsure" rule allows. v2 uses ~7% more input tokens (longer prompt) and ~8% fewer output tokens.

The honest reading: **the eval is saturated.** Once the harness bugs were fixed, nearly every v1 "failure" on the dev set turned out to be a labelling bug, not a model error, and at 100% the set cannot tell two prompts apart. v2 stays the default because it addresses a model behaviour seen on the dev set (leaving the currency empty), not because it scored better. The next step is a harder, more varied set, so that prompt changes can be measured.

### A harder set (`--difficulty hard`)

To give the eval headroom again, hard mode adds what makes real apps harder to read, with the answer key still exact:

- **Varied design:** total shown in a card, a full-width colour banner or plain centred text; 5 fonts; random corner radius, accent colour and total label ("Net worth", "Patrimonio", ...)
- **Decoy amounts:** today's P/L in money and "Invested" next to the total; per-row P/L in money right under each value; promo banners with an amount ("Invite a friend and get $20")
- **Interruptions and quality:** notification pop-ups over the app header; downscaled, JPEG-compressed images (like a screenshot forwarded through a messaging app)
- **More information:** some list rows also print the unit price ("AAPL · 12 @ $245.10")

Easy mode is unchanged byte for byte (a test checks it), so all results above stay valid. Reports add a breakdown for each hard feature. As before, there is a dev set for reading failures and a held-out set for reporting:

```bash
python -m folio.synth.generate --out data/synth_hard --n 60 --seed 9 --difficulty hard
python -m folio.synth.generate --out data/synth_hard_test --n 60 --seed 10 --difficulty hard
```

Harness check on the hard dev set: oracle 100% with no needless flags; noisy extractor 35.0% silent errors, 6.7% with validators.

**First Claude run on the hard dev set** (Opus 5.5, prompt v2): 96.7% exact, **0% silent errors**, 100% review recall, 8.3% of correct answers flagged. Every miss read by hand:

| Screenshot | What happened | Whose fault |
|---|---|---|
| img_0025 | Long values in a wide font covered the price column; Claude left the prices empty and flagged it | Generator: text overlap. Hard rows now shrink amounts to fit and refuse to save a screen whose text still overlaps (tested) |
| img_0020 | Some rows printed "qty @ price" and others did not on the same screen; Claude flagged the lone number as ambiguous | Generator: real apps format all rows alike. Now all rows or none |
| img_0005 | Named an account "Gifts •••• 3912", copying the masked account number into the name | Model: harmless (value right, screen flagged), but names must be stable to match accounts across imports |
| img_0024, 0029, 0036 | Correct MXN for a bare `$` in a Spanish app, flagged "please confirm" | Prompt v2's "best guess and flag if unsure" rule |

After fixing the two generator bugs and rerunning: **98.3% exact, 0% silent errors, 100% review recall, 6.1% of correct answers flagged.** img_0020 and img_0025 are now exactly right; the only miss left is the naming slip (img_0005), and the only needless flags are the three `$` cases.

The decoy amounts, notifications and compressed images caused no errors at all. The `$` flags point at a design fix rather than a prompt fix: a user's account currency doesn't change, so the app should pass the account's known currency to the extractor (and the validators already flag a change against the previous import) instead of asking the model to infer it from every screenshot.

### Which model? Opus vs Sonnet vs Haiku on the hard held-out set

Same prompt (v2), same 60 unseen hard screenshots, with validators. Cost at list prices ($/1M input/output tokens: Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50):

| Model | Exact | Silent errors | Cut-off lists flagged | Correct but flagged | Latency | Cost per 1,000 screenshots |
|---|---|---|---|---|---|---|
| Opus 5.5 | 100% | 0% | 100% | 2.3% | 5.1 s | $22.73 |
| Sonnet 5.5 | 100% | 0% | 100% | 4.7% | 3.3 s | $10.30 |
| Haiku 5.5 | 95.0% | 0% | 100% | 14.6% | 3.4 s | **$0.64** |

Haiku's three misses were all flagged, but not equally safely:

- **img_0051**: read the Spanish quantity `3.455,11` as 3.45511, the 1000x separator misread this project is about. The quantity x price validator caught it (and Haiku also flagged doubt).
- **img_0004**: chose USD for a bare `$` in a Mexican-Spanish app, against the prompt's rule; flagged.
- **img_0033**: misread a value by 26 cents (189,996.70 as 189,996.44). Flagged only because the list was cut off: the list layout shows no unit price and a cut-off list can't be checked against the total, so **no validator could have caught it**. On a complete screen this would likely have been a silent error.

Most of Haiku's extra flags (5 of 6) are again the bare-`$` currency question, which passing the account's known currency would remove.

**Reading it:** Sonnet matches Opus here at under half the cost and is faster. Haiku is ~35x cheaper than Opus and kept 0 silent errors, but needs three times as many manual confirmations, and one of its errors was caught by luck rather than by design. With n = 60 these differences are a few screenshots each, so they are directional, not statistically solid. At personal scale (tens of screenshots a month) cost is negligible and accuracy wins: Opus or Sonnet. Haiku would only make sense at high volume, behind stronger checks (e.g. re-reading low-confidence rows with a bigger model).

### Account context: stop asking the model what it can be told

Every model's needless flags were mostly the same question: a bare `$` in a Spanish app, is it MXN? But an account's currency doesn't change, so the app should know it. With `--account-context`, each screenshot is sent with the currency the user set for that account (`AccountContext` in `schema.py`):

- **Extractor:** the setting goes in the user turn next to the image (system prompt unchanged). A bare `$` then means that currency with no flag; an explicit, different currency on screen (`US$`, `€`, a code) is reported as shown and flagged.
- **Validator:** `currency_vs_account` flags any reading whose currency differs from the setting, which also covers an account's first import, when there is no previous snapshot to compare with.
- **Eval:** `correct` gives every account its true currency. `mixed` sets ~20% of accounts to a **wrong** currency. That is the dangerous case: a model that copies the setting would agree with it, so no check could fire. A test proves a fake "blind follower" model produces silent errors in this mode.

**Haiku 5.5 with correct account settings** (hard held-out set): exact 95.0% to 96.7%, and **correct-but-flagged answers drop from 14.6% to 2.3%**. Its currency mistakes disappear; what remains are two digit misreads, both on cut-off lists that were flagged anyway.

**Haiku with ~20% wrong settings:** whenever the screen showed an explicit currency (`US$`, `€`), it reported the screen's currency and the mismatch was flagged (6 of 6). The first version of this test also had 2 "silent errors", but both were bare-`$` screens where the wrong setting swapped USD and MXN: the model followed its instructions (a bare `$` means the account's currency) and nothing on the screen could contradict it. That was a flaw in the test, now fixed (wrong settings are only chosen where the screen can contradict them, with a regression test). It also names a real limit of the design: **a wrong USD/MXN setting on an app that shows a bare `$` cannot be detected from the screenshot**, so the setting must be confirmed when the account is created.

**Rerun after that fix: still 2 silent errors, and this time they are real.** On two bare-`$` screens whose setting was wrongly EUR, Haiku reported EUR, although a `$` can never mean euros. The cause is our own context instruction: "a bare or ambiguous symbol (such as `$`) means {the account's currency}", which with a EUR setting literally says "`$` means EUR". Haiku followed it, and no validator could notice because the reading agreed with the setting. This is the failure the `mixed` mode was built to catch. **Fixed in two layers:**

1. **Wording:** the setting now only decides between the currencies a printed symbol could mean (`$` can be USD or MXN, never EUR), and a symbol that cannot mean the setting is reported as shown and flagged.
2. **A check in code:** the extractor also returns `currency_symbol` exactly as printed, and the `currency_vs_symbol` validator flags any currency the symbol cannot denote (`$` read as EUR, `US$` read as MXN). This no longer depends on the model reading the instruction carefully. A test shows a model that copies the setting but reports the symbol honestly is now caught, while one that hides the symbol still produces silent errors, so the test can still see the failure.

Adding the field changed the output schema, so the cache key now includes a schema version and older cached answers are not reused.

**Haiku after the fix** (hard held-out set):

| Haiku 5.5 | No settings | Correct settings | ~20% wrong settings |
|---|---|---|---|
| Exact | 95.0% | 98.3% | 98.3% |
| Silent errors | 0% | 0% | **0%** (was 3.3% before the fix) |
| Cut-off lists flagged | 100% | 100% | 100% |
| Correct but flagged | 14.6% | 4.7% | 5.6% |
| Wrong settings caught | n/a | n/a | **8 of 8** (was 6 of 8) |

The two bare-`$` screens set to EUR are now read as USD and MXN and flagged; the symbol check never had to fire, so it stands as a backstop. None of the remaining flags concern currency (a bank overview with no single account name, a 4-decimal price), and the only miss is a digit misread on a cut-off list, flagged anyway.

Harness check on the hard held-out set: the oracle stays perfect in every mode (no needless flags even with wrong settings); with correct settings, the noisy extractor's swapped currencies are now caught, halving its silent errors (3.3% to 1.7%).

```bash
python -m folio.evals.run --data data/synth_hard_test --extractor claude --validate --account-context correct --out reports/hard_test_opus_ctx
python -m folio.evals.run --data data/synth_hard_test --extractor claude --validate --account-context mixed --out reports/hard_test_opus_ctx_mixed
```

On these clean synthetic screens the validators added nothing on top of the model (0% silent errors before and after); their measured value is on the noisy extractor above. Synthetic screens are easier than real apps, so treat 98% as a ceiling, not a forecast.

## Bugs the first model run found in the harness

The first 5-image Claude probe scored 60% exact, but both misses were the harness's fault:

- The list layout never draws a unit price, yet labels expected one. Claude correctly returned `null` and was scored as a *silent error*. Labels now match what is on screen.
- On Windows the generator silently fell back to Pillow's built-in font, which draws `€`, `•`, `×` and `…` as boxes. Claude reported the symbol as unreadable and flagged the screenshot instead of guessing (the behaviour we want), but the label said EUR. A missing font is now an error, and a test checks the glyphs render.

Each has a regression test. Lesson: read the failures before trusting the score.

## Limitations (v1)

- One display currency per account; mixed-currency holdings are not modelled yet.
- Synthetic screens are cleaner than real apps. Plan: a small **private** set of redacted real screenshots as a reality check, never published.
- Validators that compare against history (currency change, total jump, duplicate import) need the previous snapshot of the same account; the eval set has no history, so they are covered by unit tests only.
- Ground truth tolerates extracting a half-visible row but does not require it.

## Privacy

No real balances, account numbers or keys belong in this repo. `data/`, `reports/`, `.cache/` and `.env` are git-ignored.
