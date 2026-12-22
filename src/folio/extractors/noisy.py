"""Deliberately flawed extractor that never asks for review.

Injects the failure modes we care about (dropped rows, decimal-separator misreads, wrong currency) so tests
can show the harness catches them, and that 'silent errors' (wrong AND not flagged) are counted.
"""
from __future__ import annotations

import hashlib
import random
from pathlib import Path

from typing import Optional

from ..schema import AccountContext, Snapshot
from .base import ExtractionResult


class NoisyExtractor:
    name = "noisy"

    def __init__(self, truth_by_image: dict[str, Snapshot], seed: int = 0):
        self._truth = truth_by_image
        self._seed = seed

    def extract(self, image_path: Path, context: Optional[AccountContext] = None) -> ExtractionResult:
        snap = self._truth[str(image_path)].model_copy(deep=True)
        # seed on the file name only: the full path differs across machines and OSes ('\\' vs '/'),
        # which made the README numbers irreproducible
        rng = random.Random(int(hashlib.sha256(f"{self._seed}:{Path(image_path).name}".encode()).hexdigest(), 16))
        if len(snap.positions) > 2 and rng.random() < 0.15:
            snap.positions.pop(rng.randrange(len(snap.positions)))
        if snap.positions and rng.random() < 0.10:
            p = rng.choice(snap.positions)
            if p.value:
                p.value = round(p.value / 1000, 2)  # "1.234,56" read as 1.23456
        if rng.random() < 0.05 and snap.currency:
            snap.currency = "USD" if snap.currency != "USD" else "MXN"
        snap.needs_review = False
        snap.is_partial = False  # it does not notice cut-off lists
        snap.review_reasons = []
        return ExtractionResult(snap)
