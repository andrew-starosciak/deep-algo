"""Thesis evaluation schemas."""

import datetime as _dt
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

from schemas.research import Catalyst


class ThesisScore(BaseModel):
    """Scoring dimensions for a trade thesis."""

    information_edge: int = Field(ge=1, le=10, description="1-10: Do we see what others don't?")
    volatility_pricing: int = Field(ge=1, le=10, description="1-10: Is vol cheap (low IV rank)?")
    technical_alignment: int = Field(ge=1, le=10, description="1-10: Does chart support thesis?")
    catalyst_clarity: int = Field(ge=1, le=10, description="1-10: How specific is the catalyst?")
    options_positioning: int = Field(default=5, ge=1, le=10, description="1-10: Does options market positioning confirm thesis direction?")
    timing_edge: int = Field(default=5, ge=1, le=10, description="1-10: Is NOW the right entry point?")
    risk_reward_ratio: float = Field(ge=0.0, description="Expected gain / max loss")
    overall: float = Field(default=0.0, description="Weighted composite score")

    @model_validator(mode="after")
    def compute_overall(self):
        """Weighted: info 20%, vol 15%, tech 15%, catalyst 20%, options 15%, timing 15%."""
        self.overall = round(
            self.information_edge * 0.20
            + self.volatility_pricing * 0.15
            + self.technical_alignment * 0.15
            + self.catalyst_clarity * 0.20
            + self.options_positioning * 0.15
            + self.timing_edge * 0.15,
            2,
        )
        return self


class ContractSpec(BaseModel):
    """Specific options contract recommendation."""

    ticker: str
    right: Literal["call", "put"]
    strike: Decimal
    expiry: _dt.date
    strategy: Literal["naked", "debit_spread"] = "naked"
    entry_price_low: Decimal
    entry_price_high: Decimal

    def __str__(self) -> str:
        side = self.right[0].upper()
        base = (
            f"{self.ticker} {self.strike}{side} "
            f"{self.expiry.strftime('%b %d')} "
            f"${self.entry_price_low}-${self.entry_price_high}"
        )
        if self.strategy != "naked":
            base += f" ({self.strategy.replace('_', ' ')})"
        return base


class Thesis(BaseModel):
    """A scored trade thesis with optional contract recommendation."""

    ticker: str
    direction: Literal["bullish", "bearish"]
    thesis_text: str
    catalyst: Catalyst
    scores: ThesisScore
    supporting_evidence: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    expected_move_pct: float = Field(
        default=10.0,
        description="Expected stock move if thesis plays out (%)",
    )
    catalyst_timeline_days: int = Field(
        default=30,
        description="Days until catalyst fires",
    )
    analyst_reasoning: Optional[str] = Field(
        default=None,
        description="Analyst's bull/bear debate and scoring rationale",
    )
    critic_reasoning: Optional[str] = Field(
        default=None,
        description="Critic's counter-case and score adjustment rationale",
    )
    recommended_contract: Optional[ContractSpec] = None
