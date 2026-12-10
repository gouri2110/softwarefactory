"""Automatic budget (decision D8): over the estimate => keep going in economy mode;
only the runaway guard stops a run."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from factory.config.schemas import BudgetSettings


class BudgetGuardTripped(Exception):
    """Spend or time reached the runaway guard. The run should checkpoint and stop."""


@dataclass
class BudgetTracker:
    settings: BudgetSettings
    estimate_usd: float | None = None
    estimate_minutes: float | None = None
    clock: callable = time.time
    spent_usd: float = 0.0
    started_at: float = field(default=0.0)
    soft_exceeded_noticed: bool = False

    def __post_init__(self) -> None:
        if not self.started_at:
            self.started_at = self.clock()

    def set_estimate(self, usd: float | None, minutes: float | None) -> None:
        self.estimate_usd, self.estimate_minutes = usd, minutes

    def add(self, cost_usd: float | None) -> None:
        self.spent_usd += cost_usd or 0.0

    @property
    def guard_usd(self) -> float | None:
        limits = []
        if self.estimate_usd is not None:
            limits.append(self.estimate_usd * self.settings.runaway_guard_multiplier)
        if self.settings.absolute_ceiling_usd is not None:
            limits.append(self.settings.absolute_ceiling_usd)
        return min(limits) if limits else None

    @property
    def guard_minutes(self) -> float | None:
        if self.estimate_minutes is None:
            return None
        return max(self.estimate_minutes * self.settings.time_guard_multiplier,
                   self.settings.time_guard_min_minutes)

    @property
    def elapsed_minutes(self) -> float:
        return (self.clock() - self.started_at) / 60

    @property
    def over_estimate(self) -> bool:
        return self.estimate_usd is not None and self.spent_usd > self.estimate_usd

    def check(self) -> None:
        """Call before every LLM call. Raises only at the runaway guard."""
        g = self.guard_usd
        if g is not None and self.spent_usd >= g:
            raise BudgetGuardTripped(
                f"runaway guard: spent ${self.spent_usd:.4f} >= ${g:.4f}. Resume with a higher guard if intended.")
        gm = self.guard_minutes
        if gm is not None and self.elapsed_minutes >= gm:
            raise BudgetGuardTripped(
                f"runaway guard: running {self.elapsed_minutes:.1f} min >= {gm:.1f} min.")

    def profile_override(self) -> str | None:
        """'economy' once the soft estimate is exceeded (never pauses)."""
        return "economy" if self.over_estimate else None
