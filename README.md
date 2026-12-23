# folio-agent

Reads **phone screenshots of bank, broker and crypto apps** with Claude, turns them into structured account data, and **knows when to ask a human** instead of saving a wrong number. An MCP server lets Claude run it as an agent: "here are today's screenshots, update my accounts and tell me what changed."

I hold money in five apps across Spain and Mexico, several with no API. Screenshots are the easiest way to keep a personal portfolio dashboard up to date, but money is unforgiving: one misread decimal separator changes a balance by 1000x and still looks plausible. So this project is built around one question: **how often does a wrong number get through without being flagged?**

<p align="center">
  <img src="docs/samples/table_light.png" width="230" alt="Synthetic broker app, easy set">
  &nbsp;&nbsp;
  <img src="docs/samples/hard_decoys.png" width="230" alt="Synthetic crypto app, hard set with decoy amounts">
  <br><sub>Fictional apps from the synthetic generator. Right: the hard set, with decoy amounts next to the real ones (today's P/L, "Invested", a promo amount, per-row P/L in money).</sub>
</p>

## Try the agent (5 minutes, no API key)

Demo mode runs the full agent in Claude Code on fictional accounts. The screenshots are drawn on your machine, and each comes with a scripted reading, so no image is sent to Claude and you need no API key. Everything else is real: the checks, the merging of scrolled screenshots, approvals and totals.

```bash
git clone https://github.com/EmilioCapitanX/folio-agent && cd folio-agent
pip install -e ".[mcp]"
claude mcp add folio-demo --env FOLIO_DEMO=1 -- python -m folio.mcp_server
claude
```

1. **Round 1.** Ask: *"Import the screenshots in my folio inbox and show me my portfolio."* Claude imports three accounts, including one list scrolled over two screenshots, and asks before saving each one.
2. **Round 2.** Run `python -m folio.demo next`, then ask: *"Import the new screenshots."* One reading has a dropped digit, and one screenshot is from another bank, filed under the wrong account. Watch the checks flag both and Claude ask you instead of saving them.
3. **Start over** with `python -m folio.demo reset`. The demo keeps its data in `~/.folio-demo`, apart from real data.

Demo mode skips the one step the evals measure: reading the image. For that, see the results below, or connect the real server (in [Use it with Claude](#use-it-with-claude-mcp)) with an API key.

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
3. **Check arithmetic in code; don't ask the model to.** Validators check what the screen must satisfy (quantity x price = value, rows add up to the total, currency consistent with the printed symbol and the account). They cut the broken extractor's silent errors from 33.3% to 1.7%, and caught Haiku reading the Spanish quantity `3.455,11` as 3.45511.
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
- **`mcp_server.py`, `app.py`, `store.py`, `portfolio.py`**: the agent side. Claude calls the tools; a local SQLite store keeps accounts and imports; totals, changes and allocation are computed in `portfolio.py`.

**Method:** separate dev sets (for reading failures) and held-out sets (for reporting), generated with different seeds, so prompt changes can't simply be tuned to the test. 118 tests; CI runs them plus a no-API smoke eval on every push.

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

## Use it with Claude (MCP)

`python -m folio.mcp_server` is an MCP server, so Claude Desktop, Claude Code or any MCP client can use it as tools. Claude is the agent: it matches each screenshot to an account, imports it, shows you what changed and what was flagged, and answers questions. The tools keep the guarantees:

| Tool | What it does |
|---|---|
| `list_accounts`, `add_account` | Accounts and their currency. The currency is asked for once, not guessed from a `$` |
| `list_new_screenshots` | Images in your inbox folder that haven't been imported |
| `import_screenshot` | One vision call per screenshot plus the validators, saved as **pending**, with changes since the last approved import. A list too long for one screen is imported as one set of scrolled screenshots: the overlap is removed in code, and conflicts or a missing part are flagged |
| `approve_import`, `reject_import` | Nothing changes until you approve. A flagged import is refused unless the call says you accepted its review reasons |
| `rollback_account`, `rename_account`, `set_account_currency`, `remove_account`, `restore_account` | Fix a mistake noticed after approval, and manage accounts. `remove_account` archives (keeps history); `rollback_account` restores the previous approved state |
| `backup_data`, `export_portfolio` | A copy of the database runs automatically on each approval; these make an extra copy and write a readable JSON of everything |
| `portfolio_summary`, `account_history` | Totals by account and currency, holdings merged across accounts, allocation, history: all computed in code. Currency conversion only with rates you give, never fetched silently |

Three checks were added for the agent setting: `holdings_replaced` (none of the account's previous assets appear, so Claude probably picked the wrong account), `account_changed` (the app name differs from the last import) and `duplicate_image` (the same screenshot imported twice).

**Dry run without API calls:** I replayed Claude's recorded answers from the eval cache through the MCP tools, with a client that fails on any network call. The run covered three accounts, a second screenshot of the same account, a screenshot filed under the wrong account, and a duplicate. It found two bugs before any real use:
- **A wrong-account screenshot was approved unflagged.** The name check needs the app's name, but the models left it empty on 7 to 17 of 60 hard screenshots (Sonnet 7, Haiku 15, Opus 17), usually because a notification covered the header. `holdings_replaced` now catches it from the content.
- **Empty lists reached Claude as no result at all.** MCP 2.x sends a list as one content block per item, so the tools now return objects.

**Trials on real screenshots** (5 screenshots, 4 accounts, driven from Claude Code; in the second run I checked every saved number against the phone, and all matched). Real apps broke assumptions the synthetic set never tested:
- **A silent error:** the top half of a holdings list too long for one screen was read as complete. With no total on screen, nothing could disprove it. Scrolled screenshots of one account are now one import, merged in code. Every import also reports whether its completeness could be checked against a total, and Claude asks you to confirm the count when it couldn't.
- **One ticker listed twice** ("USDC" and "USDC in Vaults") was flagged as a duplicate row. Rows within an account are now identified by ticker and name, while holdings across accounts still combine by ticker.
- **Holdings views without a total** dropped the account from the portfolio total. Its visible holdings are now reported as a floor, never added in.
- **The model's "list is cut off" is unreliable on scrolled lists.** It read the top half as complete and the bottom half as cut off, because rows were scrolled away above it. So a complete two-screenshot list was saved without a total. Each part is now told to judge only what continues below it. More importantly, when no total on screen can verify a list, approving it requires the user's explicit "these are all my holdings": the code refuses otherwise. The silent error from the first trial can no longer be approved by default. In the third run the scrolled list merged into one complete import, and the approval asked for, and recorded, that confirmation.
- **The holdings list skipped accounts without a total and coins without a value.** It now includes every approved account, and shows unvalued coins by quantity.
- Not yet handled: apps that show the unit price and quantity but not the value. Their value is left empty rather than computed.

```bash
pip install -e ".[mcp]"
claude mcp add folio --env ANTHROPIC_API_KEY=sk-ant-... -- python -m folio.mcp_server   # Claude Code
```

For Claude Desktop, add the same command under `mcpServers` in `claude_desktop_config.json`. Data stays on your machine in `FOLIO_HOME` (default `~/.folio`); `FOLIO_INBOX` sets the screenshot folder (default `~/.folio/inbox`). Screenshots are read with Claude Opus 5.5 by default (`FOLIO_MODEL` overrides it). The database is copied to `FOLIO_HOME/backups` on every approval (the last 20 are kept), so an edit is never a one-way door.

**Auto-approval (opt-in):** with `--env FOLIO_AUTO_APPROVE=clean`, an import is saved without asking only when nothing is flagged, its rows add up to the total on screen, and the account has an earlier approved import to compare against. Everything else still waits for you, and `reject_import` undoes an auto-approval while it is the account's latest. The setting is the user's, not the model's: no tool can turn it on.

### Run it for real

To track your own accounts (not the demo), connect the server with an API key:

```bash
pip install -e ".[mcp]"
# get a key at https://console.anthropic.com -> API keys (separate from a Claude.ai subscription)
claude mcp add folio --env ANTHROPIC_API_KEY=sk-ant-... -- python -m folio.mcp_server
claude
```

Then, in Claude: *"Add my broker account (USD), then import the screenshot at ~/Downloads/broker.png."* Claude reads it, shows the total and any flags, and asks before saving. Point it at a folder with `FOLIO_INBOX` and you can say "import everything new in my inbox."

- **Cost.** The server calls the Claude API to read each screenshot; that is billed per use, separate from any Claude subscription. At the measured rates a screenshot is about 2 cents on Opus, 1 cent on Sonnet, and under a tenth of a cent on Haiku (`--env FOLIO_MODEL=claude-haiku-5-5`). A monthly update of a dozen accounts is a few cents to about fifty cents. Reading is the only billed step; the checks, totals and history run locally for free.
- **Where your data lives.** Accounts and imports are in a SQLite file in `FOLIO_HOME` (default `~/.folio`), on your machine only. Nothing is uploaded except the screenshot bytes sent to the API to be read. The screenshots themselves are never stored by the server; keep or delete them yourself.
- **Backups.** Every approval first copies the database to `FOLIO_HOME/backups` (the last 20 are kept). `backup_data` makes an extra copy on demand, and `export_portfolio` writes a readable JSON of everything, so you are never locked in.
- **Fixing mistakes.** `rollback_account` undoes the last approval; `rename_account`, `set_account_currency` and `remove_account` (reversible with `restore_account`) manage accounts.
- **What it does not do yet.** No typed updates ("bought 5 VOO at 480") — screenshots only. An account holds one display currency. And the reading step has been tried on only a handful of real screenshots (see Limitations), so check the first few imports against your apps before you trust it.

## Limitations

- **Synthetic screens are cleaner than real apps**, so treat these scores as a ceiling, not a forecast. The plan is a small, private set of redacted real screenshots, never published.
- **Values with no price and no total can only be confirmed by a person, not by code.** A holding shown with a value but no unit price, on a screen with no total, has nothing to check it against. The server surfaces these (`unchecked_values`) and the approval step asks you to confirm the amounts, so the error is no longer silent — but closing it depends on you, not the code. When a total *is* shown and the rows add up, the sum is verified to ~0.1%; a single small row could still be off by less than that and pass, which matters for per-row allocation but not the account total.
- **A wrong USD/MXN account setting can't be detected from an app that shows only `$`**, so the app must confirm the currency when an account is added.
- One display currency per account. History checks (currency change, total jump, duplicate import) are unit-tested, because the eval sets have no account history.
- **The MCP workflow has been tried on only 5 real screenshots from 4 apps.** "Approve only after the user says yes" relies on the tool description and the client's confirmation prompt. The code enforces it only for flagged imports and for lists no total can verify; with auto-approval on, clean imports are saved without asking. A mistake is recoverable: `rollback_account` undoes the last approval, and every approval backs the database up first.
- **Not built yet:** text updates ("bought 5 VOO at 480"), and the serverless endpoint plus mobile review screen that connect this to my dashboard app.

## Privacy

No real balances, account numbers or API keys are in this repo; every screenshot is generated, with fictional brands. `data/`, `reports/`, `.cache/` and `.env` are git-ignored. Backups and exports stay in `FOLIO_HOME` (default `~/.folio`), outside the repo.

---

<details>
<summary><b>Lab notebook: how the results above were reached</b></summary>

### 1. Harness self-check

The broken extractor (`noisy.py`: drops rows, misreads separators, swaps currency, never flags) on the easy dev set: 99.0% position F1, 66.7% exact, 33.3% silent errors. With validators: 1.7% silent errors, 10 of 11 cut-off lists caught, and no correct extraction flagged (a test asserts the validators never fire on ground truth). What gets through is one 1000x misread on a list screen with a hidden total. (This read 6.7% until `currency_vs_symbol` was added: it now catches the three swapped currencies whose arithmetic was consistent.)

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

List labels expecting an undrawn price · Windows font drawing `€` as boxes · peso prices labelled USD · "cut-off" lists that were complete · fonts missing the French thousands separator or arrows · table text overlap · mixed row formats on one screen · machine-dependent random seeds · reports written in Windows encoding · a run with no API key that looked perfectly safe · an environment variable that silently ran "Opus" evals on Haiku · a stress test asking for the impossible · and, outside the harness, the context wording above, a wrong-account import approved because the app name was hidden, and empty tool results.

</details>
