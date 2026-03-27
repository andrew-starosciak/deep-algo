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
    trend_maturity: Literal["early", "established", "exhausted"] = "established"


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


class TrendingOIAnalysis(BaseModel):
    """Output from the trending OI analysis — ATM +/- 7 strikes positioning."""

    sentiment: Literal["bullish", "bearish", "neutral"] = "neutral"
    trend_strength: float = Field(default=0.0, ge=0.0, le=1.0, description="How dominant one side is (0=no signal, 1=extreme)")
    reversal_detected: bool = False
    call_oi_trend: Literal["increasing", "decreasing", "flat"] = "flat"
    put_oi_trend: Literal["increasing", "decreasing", "flat"] = "flat"
    difference_trend: Literal["expanding", "shrinking", "flat"] = "flat"
    net_pcr: float = Field(default=1.0, ge=0.0, description="Filtered PCR (ATM +/- 7)")
    seller_positioning: str = Field(default="", description="Brief summary of where sellers are building")


class MacroAnalysis(BaseModel):
    """Output from the macro specialist."""

    macro_context: str = ""
    catalyst: Optional[Catalyst] = None
    regime: Literal["bullish", "bearish", "neutral"] = "neutral"
