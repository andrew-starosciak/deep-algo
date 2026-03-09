"""Critic agent — stress-tests trade theses from the opposing perspective."""

from __future__ import annotations

import logging

from pydantic import BaseModel

from agents.base import BaseAgent

logger = logging.getLogger(__name__)


class CriticAgent(BaseAgent):
    """Stress-tests the analyst's thesis from the opposing perspective."""

    @property
    def role(self) -> str:
        return (
            "devil's advocate who stress-tests trade theses. "
            "You build the strongest case AGAINST the trade, identify blind spots, "
            "and adjust scores to reflect true risk. You are not contrarian for its "
            "own sake — if the thesis is strong, you say so."
        )

    @property
    def prompt_file(self) -> str:
        return "thesis_critique.md"

    async def gather_context(self, input_data: BaseModel) -> dict:
        """Inject cross-ticker system feedback and reflections."""
        ctx: dict[str, str] = {"system_feedback": "", "agent_reflections": ""}

        if not self.db:
            return ctx

        if hasattr(self.db, "pool"):
            try:
                from db.feedback import FeedbackAggregator

                aggregator = FeedbackAggregator(self.db.pool)
                ctx["system_feedback"] = await aggregator.build_analyst_feedback()
            except Exception:
                logger.debug("Could not fetch system feedback for critic", exc_info=True)

        # Per-role reflections from past trades
        ticker = getattr(input_data, "ticker", None)
        try:
            reflections = await self.db.get_agent_reflections("critic", ticker=ticker, limit=5)
            if reflections:
                ctx["agent_reflections"] = self._format_reflections(reflections, "Critic")
        except Exception:
            logger.debug("Could not fetch critic reflections", exc_info=True)

        return ctx
