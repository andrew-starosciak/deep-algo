"""Edge critic agent — challenges information edge claims on high-scoring theses."""

from __future__ import annotations

import logging

from pydantic import BaseModel

from agents.base import BaseAgent

logger = logging.getLogger(__name__)


class EdgeCriticAgent(BaseAgent):
    """Information edge skeptic for high-conviction theses (>= 7.5).

    Specifically challenges whether the market has already priced in the thesis,
    identifies consensus-in-disguise, and checks for adverse selection risk.
    """

    @property
    def role(self) -> str:
        return (
            "information edge skeptic who challenges whether trade theses represent "
            "genuine alpha or consensus-in-disguise. You ask: who is on the other side "
            "of this trade? Why hasn't the market priced this in? Are we the smart money "
            "or the exit liquidity? You can aggressively downgrade the information_edge "
            "score if the thesis is consensus."
        )

    @property
    def prompt_file(self) -> str:
        return "edge_critique.md"

    async def gather_context(self, input_data: BaseModel) -> dict:
        return {}
