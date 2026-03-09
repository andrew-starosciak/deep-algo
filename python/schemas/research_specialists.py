"""Focused sub-schemas for parallel research specialists."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

from schemas.research import Catalyst, NewsItem, OptionsFlowSummary, TechnicalLevels


class TechnicalsAnalysis(BaseModel):
    """Output from the technicals specialist."""

    technicals: TechnicalLevels
    key_observations: list[str] = Field(default_factory=list)
    trend_strength: int = Field(default=5, ge=1, le=10)


class NewsAnalysis(BaseModel):
    """Output from the news specialist."""

    news_summary: str = ""
    news_items: list[NewsItem] = Field(default_factory=list)
    sentiment: Literal["bullish", "bearish", "neutral"] = "neutral"
    urgency_score: int = Field(default=5, ge=1, le=10)


class OptionsFlowAnalysis(BaseModel):
    """Output from the options flow specialist."""

    options_flow: OptionsFlowSummary = Field(default_factory=OptionsFlowSummary)
    flow_bias: Literal["bullish", "bearish", "neutral"] = "neutral"
    smart_money_signal: bool = False
    iv_rank: float = Field(default=50.0, ge=0.0, le=100.0)


class MacroAnalysis(BaseModel):
    """Output from the macro specialist."""

    macro_context: str = ""
    catalyst: Optional[Catalyst] = None
    regime: Literal["bullish", "bearish", "neutral"] = "neutral"
