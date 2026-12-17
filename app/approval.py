"""Shared models for human review checkpoints."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


class HumanReviewCancelled(RuntimeError):
    """Raised when a human explicitly stops a review checkpoint."""


@dataclass(frozen=True, slots=True)
class PlanReviewDecision:
    """Result of reviewing a generated reproduction plan."""

    action: Literal["approve", "revise", "stop"]
    feedback: str | None = None
    selected_experiment_id: str | None = None
