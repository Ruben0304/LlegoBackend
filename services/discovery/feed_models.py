"""Modelos internos del feed."""

from dataclasses import dataclass
from typing import Any, Dict


@dataclass
class ScoredFeedProduct:
    """Product with scoring breakdown for feed sections."""

    product: Any
    score: float
    section_scores: Dict[str, float]  # Desglose de scores por factor
