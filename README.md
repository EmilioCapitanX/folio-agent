# folio-agent

Reads **phone screenshots of bank, broker and crypto apps** with Claude, turns them into structured account data, and **knows when to ask a human** instead of saving a wrong number.

I hold money in five apps across Spain and Mexico, several with no API. Screenshots are the easiest way to keep a personal portfolio dashboard up to date, but money is unforgiving: one misread decimal separator changes a balance by 1000x and still looks plausible. So this project is built around one question: **how often does a wrong number get through without being flagged?**

<p align="center">
  <img src="docs/samples/table_light.png" width="230" alt="Synthetic broker app, easy set">
  &nbsp;&nbsp;
  <img src="docs/samples/hard_decoys.png" width="230" alt="Synthetic crypto app, hard set with decoy amounts">
  <br><sub>Fictional apps from the synthetic generator. Right: the hard set, with decoy amounts next to the real ones (today's P/L, "Invested", a promo amount, per-row P/L in money).</sub>
</p>

## Results at a glance

On 60 unseen screenshots from the hard synthetic set (varied designs, decoy amounts, notifications, compressed images), with deterministic validators:

| Model | Exactly right | **Silent errors** | Cut-off lists flagged | Correct but flagged | Latency | Cost per 1,000 screenshots |
|---|---|---|---|---|---|---|
| Claude Opus 5.5 | 100% | **0%** | 100% | 2.3% | 5.1 s | $22.73 |
| Claude Sonnet 5.5 | 100% | **0%** | 100% | 4.7% | 3.3 s | $10.30 |
| Claude Haiku 5.5 | 95.0% | **0%** | 100% | 14.6% | 3.4 s | $0.64 |
| Haiku 5.5 + account currency setting | 98.3% | **0%** | 100% | 4.7% | 3.8 s | $0.72 |

*Silent error* = wrong **and** not flagged for review, the failure that matters. With 60 screenshots, gaps of one to three screenshots are directional, not statistically solid.

**What I'd take from it:** Opus and Sonnet read these screens perfectly. Haiku is 35x cheaper and stayed safe, but asked for help three times as often. Most of those questions were "does `$` mean USD or MXN?", and telling the model the account's currency (the app knows it) brought Haiku close to the bigger models. The app defaults to Opus, because at personal scale cost is negligible and accuracy wins; evals default to Haiku, so they can be rerun freely.

## What I learned

1. **Score what hurts, not what's easy to score.** A deliberately broken extractor that drops rows and misreads separators scores **99.0% row-level F1** but has a **33.3% silent-error rate**. The headline metrics are snapshot-level exactness and silent errors.
2. **Read every failure before trusting a score.** Claude's first misses were mostly *my* bugs: labels expecting a price that isn't on screen, a Windows font drawing `€` as boxes, Mexican stocks priced in pesos but labelled USD, text overlapping in a wide font. In one case the model's world knowledge flagged the bad data ("this looks like an MXN price"). A dozen harness bugs were found this way, each now pinned by a regression test.
3. **Check arithmetic in code; don't ask the model to.** Validators check what the screen must satisfy (quantity x price = value, rows add up to the total, currency consistent with the printed symbol and the account). They cut the broken extractor's silent errors from 33.3% to 6.7%, and caught Haiku reading the Spanish quantity `3.455,11` as 3.45511.
4. **A saturated eval can't tell you anything.** Prompt v1 and v2 both scored 100% on the first held-out set, so I built a harder generator instead of claiming a prompt win.
5. **Don't make the model infer what the app can tell it.** Passing the account's currency removed most needless confirmations. A stress test with deliberately wrong settings then found a real silent-error bug *in my own instruction* ("a bare `$` means the account's currency" told the model `$` means EUR). I fixed it in two layers: clearer wording, plus a code check that the currency matches the printed symbol.

## How it works

```
 synthetic generator ──▶ screenshot ──▶ extractor ──▶ Snapshot ──▶ validators ──▶ save, or ask the user
 (exact answer key)          │           (Claude:        (pydantic)   (arithmetic,
                             │            structured                    currency,
              account settings ──────▶    outputs)                      history)
                                                │
                                   eval harness: compare with the answer key,
                                   report silent errors, review recall, cost, by slice
```

- **`schema.py`**: `Position` and `Snapshot` (one account on one screenshot), plus `AccountContext` (what the user set for the account) and `Transaction` (for planned text updates).
- **`extractors/claude.py`**: one vision call using structured outputs (`messages.parse(output_format=Snapshot)`), so the answer always matches the schema. The system prompt says to report only what is visible, ignore decoys, and flag doubt. Answers are cached on disk by image, model, prompt version, account context and schema version, so re-scoring is free.
- **`validate.py`**: deterministic checks that only ever *flag*, never edit numbers.
- **`synth/generate.py`**: draws fictional apps with an exact answer key, in English, Spanish and French number formats, USD, EUR and MXN, list/cards/table layouts, light and dark themes, cut-off lists and hidden totals. `--difficulty hard` adds varied designs, 5 fonts, decoy amounts, promo banners, notification pop-ups and JPEG-compressed, downscaled images.
- **`evals/`**: the runner and metrics. Every report breaks results down by language, layout, account type and each hard-mode feature.
- **`extractors/oracle.py`, `noisy.py`**: a perfect and a deliberately broken extractor, which check that the harness itself scores correctly.

**Method:** separate dev sets (for reading failures) and held-out sets (for reporting), generated with different seeds, so prompt changes can't simply be tuned to the test. 74 tests; CI runs them plus a no-API smoke eval on every push.

## Run it

```bash
pip install -e ".[dev,claude]"
pytest -q
python -m folio.synth.generate --out data/synth_hard_test --n 60 --seed 10 --difficulty hard
python -m folio.evals.run --data data/synth_hard_test --extractor oracle --validate      # harness check, no API
export ANTHROPIC_API_KEY=...                                                             # never commit this
python -m folio.evals.run --data data/synth_hard_test --extractor claude --validate --limit 5
python -m folio.evals.run --data data/synth_hard_test --extractor claude --validate --account-context correct --out reports/haiku_ctx
python -m folio.evals.run --data data/synth_hard_test --extractor claude --validate --model claude-opus-5-5 --out reports/opus
```

Useful options: `--prompt v1|v2`, `--model`, `--account-context none|correct|mixed` (`mixed` deliberately sets about 20% of accounts to a wrong currency), `--limit`. Evals default to Claude Haiku 5.5 (about $0.04 per 60 screenshots). The app defaults to Claude Opus 5.5. If every request fails the same way (for example, no API key), the run stops early rather than writing a report that looks perfectly safe.

## Limitations

- **Synthetic screens are cleaner than real apps**, so treat these scores as a ceiling, not a forecast. The plan is a small, private set of redacted real screenshots, never published.
- **One known validator blind spot:** on a list that shows no unit price, a small misread on a complete screen can pass the 0.1% total check. Haiku's 26-cent misread was caught only because that list was cut off anyway.
- **A wrong USD/MXN account setting can't be detected from an app that shows only `$`**, so the app must confirm the currency when an account is added.
- One display currency per account. History checks (currency change, total jump, duplicate import) are unit-tested, because the eval sets have no account history.
- **Not built yet:** text updates ("bought 5 VOO at 480"), and the serverless endpoint plus mobile review screen that connect this to my dashboard app.

## Privacy

No real balances, account numbers or API keys are in this repo; every screenshot is generated, with fictional brands. `data/`, `reports/`, `.cache/` and `.env` are git-ignored.

---

<details>
<summary><b>Lab notebook: how the results above were reached</b></summary>

### 1. Harness self-check

The broken extractor (`noisy.py`: drops rows, misreads separators, swaps currency, never flags) on the easy dev set: 99.0% position F1, 66.7% exact, 33.3% silent errors. With validators: 6.7% silent errors, 10 of 11 cut-off lists caught, and no correct extraction flagged (a test asserts the validators never fire on ground truth). What gets through is three swapped currencies with consistent arithmetic, and one 1000x misread on a list screen with a hidden total.

### 2. First Claude run (Opus 5.5, prompt v1, easy dev set): 98.3% exact, 0% silent errors

| Screenshot | What happened | Whose fault |
|---|---|---|
| img_0042 | Left the currency empty for a `$` in an English app ("bank name could mean MXN"), and flagged it | Model, over-cautious |
| img_0036 | Read all 6 rows and said "complete"; the label said "cut off" | Label: the last row was fully readable |
| img_0016, 0022, 0030 | Flagged Mexican stocks priced in EUR/USD as "looks like an MXN price" | Generator: peso-level prices labelled USD. The model caught a data bug |
| img_0040 | Guessed MXN correctly for a bare `$`, flagged it as ambiguous | Reasonable caution |

An earlier 5-image probe had already exposed two more harness bugs: labels expecting a price the list layout never draws, and a Windows font fallback drawing `€` as boxes. Claude reported the symbol as unreadable instead of guessing.

### 3. Prompt v1 vs v2 on a held-out set: no measurable difference

v2 (always give a best-guess currency; define "cut off" the way the labels do) was written from the failures above, so it was compared on 60 new screenshots: both scored 100% exact and 0% silent errors, and v2 added one needless flag. The eval was saturated, so v2 stays the default only because it fixes an observed behaviour (leaving the currency empty), not because it scored better.

### 4. The hard set

Hard mode was built to give the eval headroom: varied headers, fonts, colours and labels; decoy amounts; promo banners; notifications; lossy images. The easy generator's output is unchanged byte for byte (tested). Opus on the hard dev set: 96.7% exact, then **98.3% exact, 0% silent errors** after fixing two more generator bugs that the misses revealed (long values overlapping the price column in a wide font; some rows on a screen showing a price and others not). The remaining model slip was naming an account "Gifts •••• 3912". The decoy amounts, notifications and compressed images caused no errors.

### 5. Model comparison (hard held-out set)

The table at the top. Haiku's three misses were all flagged, but not equally safely: a 1000x separator misread caught by the quantity x price check; USD chosen for a Mexican-Spanish `$`; and a 26-cent misread caught only because its list was cut off (the blind spot under Limitations).

### 6. Account currency setting

With the correct currency passed in, Haiku's needless flags fell from 14.6% to 2.3%. The `mixed` stress test sets about 20% of accounts to a wrong currency: a model that copies the setting would agree with it, and no check could fire. Two rounds of findings:

- **Test bug:** some wrong settings swapped USD and MXN on screens showing only `$`, which nothing on screen can contradict. Wrong settings are now only chosen where the screen can contradict them.
- **Real bug in my instruction:** "a bare `$` means the account's currency" told Haiku that `$` means EUR, and it copied two wrong settings silently. Fixed by rewording, plus `currency_symbol` (as printed) in the schema and a `currency_vs_symbol` validator, so the check doesn't depend on the model. After the fix: all 8 wrong settings caught, 0% silent errors, 98.3% exact.

### Bugs found by reading failures (each has a regression test)

List labels expecting an undrawn price · Windows font drawing `€` as boxes · peso prices labelled USD · "cut-off" lists that were complete · fonts missing the French thousands separator or arrows · table text overlap · mixed row formats on one screen · machine-dependent random seeds · reports written in Windows encoding · a run with no API key that looked perfectly safe · an environment variable that silently ran "Opus" evals on Haiku · a stress test asking for the impossible · and, outside the harness, the context wording above.

</details>
