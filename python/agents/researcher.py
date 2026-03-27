"""Researcher agent — gathers market data and synthesizes via LLM.

Supports two modes:
1. Parallel specialists (default): 4 focused LLM calls in parallel (~3x faster)
2. Monolithic fallback: single LLM call via BaseAgent.execute() (if any specialist fails)
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import BaseModel

from agents.base import BaseAgent
from openclaw.llm import LLMClient
from research.pipeline import ResearchPipeline
from research.specialists import (
    MacroSpecialist,
    NewsSpecialist,
    OptionsFlowSpecialist,
    TechnicalsSpecialist,
)
from schemas.research import ResearchSummary
from schemas.research_specialists import (
    MacroAnalysis,
    NewsAnalysis,
    OptionsFlowAnalysis,
    TechnicalsAnalysis,
)

T = TypeVar("T", bound=BaseModel)

logger = logging.getLogger(__name__)

# Section headers used by ResearchPipeline.gather()
SECTION_LABELS = {
    "NEWS": "news",
    "TECHNICALS": "technicals",
    "OPTIONS FLOW": "flow",
    "TRENDING OI": "flow",
    "EARNINGS": "macro",
    "MACRO": "macro",
    "SECTOR CONTEXT": "macro",
    "PRE-MARKET": "technicals",
    "MARKET REGIME": "macro",
    "REDDIT SENTIMENT": "news",
    "ECONOMIC CALENDAR": "macro",
    "SECTOR ROTATION": "macro",
    "EARNINGS TRANSCRIPT": "news",
    "FUNDAMENTALS": "macro",
}


def _extract_iv_rank(raw_data: str) -> float | None:
    """Parse IV Rank percentage from raw technicals text."""
    match = re.search(r"IV Rank:\s*([\d.]+)%", raw_data)
    if match:
        try:
            val = float(match.group(1))
            if 0.0 <= val <= 100.0:
                return val
        except ValueError:
            pass
    return None


def _parse_sections(raw: str) -> dict[str, str]:
    """Split raw markdown by ## SECTION headers into category buckets."""
    buckets: dict[str, list[str]] = {"news": [], "technicals": [], "flow": [], "macro": []}
    current_label = None

    for line in raw.split("\n"):
        if line.startswith("## "):
            header = line[3:].strip()
            current_label = SECTION_LABELS.get(header)
        elif current_label:
            buckets.setdefault(current_label, []).append(line)

    return {k: "\n".join(v) for k, v in buckets.items()}


class ResearcherAgent(BaseAgent):
    """Gathers data from multiple sources, then uses LLM to synthesize."""

    def __init__(self, llm: LLMClient, db: Any = None):
        super().__init__(llm, db)
        self.pipeline = ResearchPipeline()
        self._raw_data: str | None = None
        # Create specialist instances (reuse across calls)
        self._tech_specialist = TechnicalsSpecialist()
        self._news_specialist = NewsSpecialist()
        self._flow_specialist = OptionsFlowSpecialist()
        self._macro_specialist = MacroSpecialist()

    @property
    def role(self) -> str:
        return (
            "senior equity research analyst specializing in options trading. "
            "You synthesize news, technicals, options flow, and macro data "
            "into actionable research summaries with opportunity scores (1-10)."
        )

    @property
    def prompt_file(self) -> str:
        return "research_synthesis.md"

    async def gather_context(self, input_data: BaseModel) -> dict:
        """Run the research pipeline to gather raw data before LLM synthesis.

        Caches the result so it's not re-gathered on monolithic fallback.
        """
        if self._raw_data is not None:
            # Already gathered (parallel path called us first)
            data = input_data.model_dump()
            return {"raw_data": self._raw_data, "ticker": data.get("ticker", "")}

        data = input_data.model_dump()
        ticker = data.get("ticker", "")
        mode = data.get("mode", "premarket")

        logger.info("Gathering research data for %s (mode=%s)", ticker, mode)
        raw = await self.pipeline.gather(ticker, mode)
        self._raw_data = raw
        return {"raw_data": raw, "ticker": ticker}

    async def execute(self, step_id, input_data, output_schema):
        """Execute with parallel specialists, falling back to monolithic on failure."""
        # Reset cache for this execution
        self._raw_data = None
        # Pass through direction hint if provided
        self._direction_hint = getattr(input_data, "direction_hint", None)

        # Always gather context first
        extra_context = await self.gather_context(input_data)
        ticker = extra_context["ticker"]
        raw = extra_context["raw_data"]

        # Try parallel specialist path
        try:
            result = await self._execute_parallel(ticker, raw)
            logger.info("Parallel specialist research completed for %s", ticker)
            return result
        except Exception:
            logger.warning(
                "Parallel specialists failed for %s — falling back to monolithic",
                ticker, exc_info=True,
            )

        # Fallback: original monolithic LLM call (gather_context will use cached raw)
        result = await self._execute_monolithic(step_id, input_data, output_schema)
        return result

    async def _execute_parallel(self, ticker: str, raw: str) -> ResearchSummary:
        """Run 4 specialists in parallel and merge results."""
        sections = _parse_sections(raw)
        start = time.monotonic()

        tech_task = self._tech_specialist.analyze(
            sections.get("technicals", ""), ticker, TechnicalsAnalysis
        )
        news_task = self._news_specialist.analyze(
            sections.get("news", ""), ticker, NewsAnalysis
        )
        flow_task = self._flow_specialist.analyze(
            sections.get("flow", ""), ticker, OptionsFlowAnalysis
        )
        macro_task = self._macro_specialist.analyze(
            sections.get("macro", ""), ticker, MacroAnalysis
        )

        results = await asyncio.gather(
            tech_task, news_task, flow_task, macro_task,
            return_exceptions=True,
        )

        # Check for failures — if any specialist failed, raise to trigger fallback
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                names = ["technicals", "news", "flow", "macro"]
                raise RuntimeError(f"Specialist {names[i]} failed: {r}") from r

        tech: TechnicalsAnalysis = results[0]
        news_result: NewsAnalysis = results[1]
        flow: OptionsFlowAnalysis = results[2]
        macro: MacroAnalysis = results[3]

        elapsed = time.monotonic() - start
        logger.info("4 specialists completed in %.1fs for %s", elapsed, ticker)

        # Merge into ResearchSummary
        summary = ResearchSummary(
            ticker=ticker,
            timestamp=datetime.now(timezone.utc),
            direction_hint=getattr(self, "_direction_hint", None),
            news_summary=news_result.news_summary,
            news_items=news_result.news_items,
            technicals=tech.technicals,
            options_flow=flow.options_flow,
            catalyst=macro.catalyst,
            macro_context=macro.macro_context,
            iv_rank=flow.iv_rank,
            opportunity_score=self._compute_opportunity_score(tech, news_result, flow, macro),
            key_observations=tech.key_observations,
        )

        # Override iv_rank from raw data if available
        parsed_iv = _extract_iv_rank(raw)
        if parsed_iv is not None:
            summary.iv_rank = parsed_iv

        return summary

    def _compute_opportunity_score(
        self,
        tech: TechnicalsAnalysis,
        news: NewsAnalysis,
        flow: OptionsFlowAnalysis,
        macro: MacroAnalysis,
    ) -> int:
        """Deterministically combine specialist signals into 1-10 score."""
        score = 5.0  # neutral baseline

        # Trend strength contributes
        score += (tech.trend_strength - 5) * 0.2

        # News urgency contributes
        score += (news.urgency_score - 5) * 0.15

        # Smart money signal is a strong positive
        if flow.smart_money_signal:
            score += 1.0

        # Catalyst presence boosts score
        if macro.catalyst is not None:
            score += 0.5

        return max(1, min(10, round(score)))

    async def _execute_monolithic(self, step_id, input_data, output_schema):
        """Fallback: original single LLM call via BaseAgent."""
        result = await super().execute(step_id, input_data, output_schema)

        # Override iv_rank if we can parse it directly from raw data
        if hasattr(result, "iv_rank") and self._raw_data:
            parsed_iv = _extract_iv_rank(self._raw_data)
            if parsed_iv is not None and result.iv_rank != parsed_iv:
                logger.info(
                    "Correcting iv_rank: LLM said %.1f, raw data says %.1f",
                    result.iv_rank, parsed_iv,
                )
                result.iv_rank = parsed_iv

        return result
