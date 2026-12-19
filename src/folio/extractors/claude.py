"""Baseline extractor: one Claude vision call with a forced tool call that returns a validated Snapshot.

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

PROMPT_VERSION = "v1"
DEFAULT_MODEL = os.environ.get("FOLIO_MODEL", "claude-sonnet-5-5")
TOOL_NAME = "record_snapshot"

SYSTEM_PROMPT = """You extract the state of ONE financial account from ONE phone screenshot.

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


class ClaudeExtractor:
    name = "claude"

    def __init__(self, model: str = DEFAULT_MODEL, client: Any = None, cache_dir: Optional[Path] = Path(".cache/extract")):
        self.model = model
        self.cache_dir = cache_dir
        if client is None:
            import anthropic  # imported lazily so the rest of the repo works without the SDK

            client = anthropic.Anthropic()
        self.client = client

    def _cache_path(self, image_bytes: bytes) -> Optional[Path]:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(image_bytes + self.model.encode() + PROMPT_VERSION.encode()).hexdigest()
        return Path(self.cache_dir) / f"{key}.json"

    def extract(self, image_path: Path) -> ExtractionResult:
        data = Path(image_path).read_bytes()
        cp = self._cache_path(data)
        if cp and cp.exists():
            d = json.loads(cp.read_text())
            return ExtractionResult(Snapshot.model_validate(d["snapshot"]), d["in"], d["out"], d["lat"])

        t0 = time.perf_counter()
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=SYSTEM_PROMPT,
            tools=[{"name": TOOL_NAME, "description": "Record the extracted account snapshot.",
                    "input_schema": Snapshot.model_json_schema()}],
            tool_choice={"type": "tool", "name": TOOL_NAME},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                             "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": "Extract this account screenshot."},
            ]}],
        )
        latency = time.perf_counter() - t0
        block = next(b for b in resp.content if getattr(b, "type", None) == "tool_use" and b.name == TOOL_NAME)
        snap = Snapshot.model_validate(block.input)
        res = ExtractionResult(snap, resp.usage.input_tokens, resp.usage.output_tokens, latency)
        if cp:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"snapshot": snap.model_dump(), "in": res.input_tokens,
                                      "out": res.output_tokens, "lat": latency}))
        return res
