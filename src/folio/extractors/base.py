from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from typing import Optional

from ..schema import AccountContext, Snapshot


@dataclass
class ExtractionResult:
    snapshot: Snapshot
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0


class Extractor(Protocol):
    name: str

    def extract(self, image_path: Path, context: Optional[AccountContext] = None) -> ExtractionResult: ...
