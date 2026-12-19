"""Returns ground truth. Exists to prove the harness scores a perfect extractor as perfect."""
from __future__ import annotations

from pathlib import Path

from ..schema import Snapshot
from .base import ExtractionResult


class OracleExtractor:
    name = "oracle"

    def __init__(self, truth_by_image: dict[str, Snapshot]):
        self._truth = truth_by_image

    def extract(self, image_path: Path) -> ExtractionResult:
        return ExtractionResult(self._truth[str(image_path)].model_copy(deep=True))
