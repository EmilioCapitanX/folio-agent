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

from ..schema import Snapshot
from .base import ExtractionResult

DEFAULT_MODEL = os.environ.get("FOLIO_MODEL", "claude-opus-5-5")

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
PROMPT_VERSION = os.environ.get("FOLIO_PROMPT", "v2")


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

    def _cache_path(self, image_bytes: bytes) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(image_bytes + self.model.encode() + self.prompt_version.encode()).hexdigest()
        return Path(self.cache_dir) / f"{key}.json"

    def extract(self, image_path: Path) -> ExtractionResult:
        data = Path(image_path).read_bytes()
        cp = self._cache_path(data)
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
                {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                             "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": "Extract this account screenshot."},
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
