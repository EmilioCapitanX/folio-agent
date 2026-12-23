"""Baseline extractor: one Claude vision call with structured outputs that returns a validated Snapshot.

Current models reject forced tool_choice ("tool"/"any"), so the schema is enforced with structured outputs
(messages.parse + output_format) instead of a forced tool call.

Reads ANTHROPIC_API_KEY from the environment. Model is configurable via FOLIO_MODEL.
Responses are cached on disk by (image bytes, model, prompt version) so re-running evals is free.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from ..schema import AccountContext, Snapshot
from .base import ExtractionResult

# Production default: the most accurate model (100% exact, fewest needless flags on the hard held-out set).
# FOLIO_MODEL overrides it for the app only; evals choose their model separately (evals/run.py).
PRODUCTION_MODEL = "claude-opus-5-5"
DEFAULT_MODEL = os.environ.get("FOLIO_MODEL", PRODUCTION_MODEL)

PROMPT_V1 = """You extract the state of ONE financial account from ONE phone screenshot.

Rules:
- Report only what is visible. Never guess or fill in numbers you cannot read; use null instead.
- Number formats vary by app language. Decide the thousands/decimal convention from the whole screen
  (1,234.56 vs 1.234,56 vs 1 234,56) and output plain floats (1234.56). Be consistent across the screen.
- The currency symbol '$' can mean USD or MXN. Use language, other symbols and context to decide; if truly
  ambiguous, set needs_review with a reason.
- Ignore daily-change percentages, arrows, icons and navigation. They are never quantities, prices or values.
- Include only rows that are FULLY visible. If the list is cut off at the bottom or scrolled, set
  is_partial=true and needs_review=true.
- If the total balance is hidden or masked (dots), set displayed_total=null.
- If you are unsure about any field, lower that row's confidence below 0.8 and set needs_review=true with a reason.
- Do not do arithmetic to fix numbers. Transcribe what is shown."""

# v2: each change answers a failure read by hand in the v1 baseline (README, "failure analysis").
#  1. img_0042: v1 left currency null for a '$' in an English UI and flagged it. Null forces a manual fix
#     even when the answer is clear, so v2 always asks for the best-guess code and keeps the flag for doubt.
#  2. img_0036: v1 and the label disagreed on what "cut off" means. v2 defines it the way the labels do.
PROMPT_V2 = """You extract the state of ONE financial account from ONE phone screenshot.

Rules:
- Report only what is visible. Never guess or fill in numbers you cannot read; use null instead.
- Number formats vary by app language. Decide the thousands/decimal convention from the whole screen
  (1,234.56 vs 1.234,56 vs 1 234,56) and output plain floats (1234.56). Be consistent across the screen.
- Currency: always give your best-guess ISO 4217 code when any currency symbol or code is visible; never leave it
  null in that case. Explicit forms decide it (US$ = USD, MX$ = MXN, EUR or € = EUR). A bare '$' follows the app's
  language convention: in a Spanish (Mexico) interface it means MXN, in an English (US) interface it means USD.
  Brand or account names are not evidence of currency. If you are still unsure, keep your best guess and set
  needs_review with a reason.
- Ignore daily-change percentages, arrows, icons and navigation. They are never quantities, prices or values.
- Include rows whose name and value are fully readable. A row cut off by the bottom of the screen may be
  included if its name and value are both completely readable; otherwise leave it out.
- is_partial means rows of this account are missing from the screen: a row is cut off so its value cannot be read,
  or the list clearly continues below the visible area. If every row of the account is visible and readable,
  is_partial is false. If is_partial is true, also set needs_review=true.
- If the total balance is hidden or masked (dots), set displayed_total=null.
- If you are unsure about any field, lower that row's confidence below 0.8 and set needs_review=true with a reason.
- Do not do arithmetic to fix numbers. Transcribe what is shown."""

PROMPTS = {"v1": PROMPT_V1, "v2": PROMPT_V2}

# Bump when Snapshot's fields change: the output schema is part of the request, so older cached answers (which
# lack newer fields such as currency_symbol) must not be reused.
SCHEMA_VERSION = "2"

# Sent in the user turn next to the image, so the system prompt (and its version) is unchanged.
# The first version said "a bare symbol such as '$' means {currency}", which with a EUR setting literally says
# "'$' means EUR"; Haiku followed it and copied wrong settings silently. The setting now only resolves symbols
# that can mean it, and the validators check symbol vs currency in code as well.
CONTEXT_TEMPLATE = """Account settings from the user: this account's currency is {currency}.
- Use this setting only to decide between the currencies a symbol on screen could mean. For example, '$' can mean
  USD or MXN (never EUR), 'US$' only USD, 'MX$' only MXN, '€' only EUR.
- If the printed symbol or code could mean {currency}, report {currency} and do not flag the currency just because
  the symbol is ambiguous.
- If the printed symbol or code cannot mean {currency}, report the currency the screen shows, not the setting, and
  set needs_review with a reason: the setting may be wrong or the app may have switched currency.
- Report currency_symbol exactly as printed."""


SCROLL_TEMPLATE = """This is screenshot {part} of {parts} of the same account's list, taken while scrolling; the app
merges them in code and checks the result against the total. Rows cut off at the top or bottom edge are expected:
leave them out as usual, and do not set needs_review just because the list continues above or below this screen.
Rows above this screen are covered by the earlier screenshots, so set is_partial only if the list continues BELOW
this screen. Set needs_review only for doubts about the rows you report, the total or the currency."""


def user_text(context: Optional[AccountContext]) -> str:
    base = "Extract this account screenshot."
    if context is None:
        return base
    text = CONTEXT_TEMPLATE.format(currency=context.currency)
    if context.parts and context.parts > 1:  # single screenshots keep the exact text (and cache keys) evals used
        text += "\n\n" + SCROLL_TEMPLATE.format(part=context.part, parts=context.parts)
    return text + "\n\n" + base
PROMPT_VERSION = os.environ.get("FOLIO_PROMPT", "v2")


def media_type(data: bytes) -> str:
    """Image type from the file's first bytes: phone screenshots are often JPEG, and the API rejects a wrong label."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    raise ValueError("not a PNG, JPEG, WebP or GIF image")


class ClaudeExtractor:
    name = "claude"

    def __init__(self, model: str = DEFAULT_MODEL, client: Any = None, cache_dir: Optional[Path] = Path(".cache/extract"),
                 prompt_version: str = PROMPT_VERSION):
        if prompt_version not in PROMPTS:
            raise ValueError(f"unknown prompt version {prompt_version!r}; choose from {sorted(PROMPTS)}")
        self.model = model
        self.prompt_version = prompt_version
        self.cache_dir = cache_dir
        if client is None:
            import anthropic  # imported lazily so the rest of the repo works without the SDK

            client = anthropic.Anthropic()
        self.client = client

    def _cache_path(self, image_bytes: bytes, context: Optional[AccountContext] = None) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        extra = b"" if context is None else user_text(context).encode()
        schema = b"" if SCHEMA_VERSION == "1" else f"schema{SCHEMA_VERSION}".encode()
        key = hashlib.sha256(image_bytes + self.model.encode() + self.prompt_version.encode() + extra + schema).hexdigest()
        return Path(self.cache_dir) / f"{key}.json"

    def extract(self, image_path: Path, context: Optional[AccountContext] = None) -> ExtractionResult:
        data = Path(image_path).read_bytes()
        cp = self._cache_path(data, context)
        if cp and cp.exists():
            d = json.loads(cp.read_text())
            return ExtractionResult(Snapshot.model_validate(d["snapshot"]), d["in"], d["out"], d["lat"])

        t0 = time.perf_counter()
        resp = self.client.messages.parse(
            model=self.model,
            max_tokens=16000,
            system=PROMPTS[self.prompt_version],
            output_format=Snapshot,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type(data),
                                             "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": user_text(context)},
            ]}],
        )
        latency = time.perf_counter() - t0
        # a refusal or a truncated answer is a failure: the eval runner routes it to review, never guesses
        if resp.stop_reason != "end_turn" or resp.parsed_output is None:
            raise RuntimeError(f"no snapshot returned (stop_reason={resp.stop_reason})")
        snap = Snapshot.model_validate(resp.parsed_output.model_dump())
        res = ExtractionResult(snap, resp.usage.input_tokens, resp.usage.output_tokens, latency)
        if cp:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"snapshot": snap.model_dump(), "in": res.input_tokens,
                                      "out": res.output_tokens, "lat": latency}))
        return res
