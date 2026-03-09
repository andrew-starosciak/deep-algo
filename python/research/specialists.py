"""Parallel research specialists — each handles one section of research."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from openclaw.llm import LLMClient

T = TypeVar("T", bound=BaseModel)

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent.parent / "prompts"

SPECIALIST_MODEL = "claude-haiku-4-5-20251001"


class BaseSpecialist:
    """Base class for research specialists."""

    def __init__(self, llm: LLMClient | None = None):
        self.llm = llm or LLMClient(model=SPECIALIST_MODEL)

    @property
    def prompt_file(self) -> str:
        raise NotImplementedError

    @property
    def system_role(self) -> str:
        raise NotImplementedError

    def _load_prompt(self) -> str:
        path = PROMPTS_DIR / self.prompt_file
        if path.exists():
            return path.read_text()
        return f"You are a {self.system_role}. Analyze the input and produce structured output."

    async def analyze(self, raw_section: str, ticker: str, schema: type[T]) -> T:
        """Analyze a raw data section and return structured output."""
        prompt_template = self._load_prompt()
        prompt = prompt_template.replace("{raw_data}", raw_section).replace("{ticker}", ticker)
        return await self.llm.structured_output(
            system=f"You are a {self.system_role}.",
            prompt=prompt,
            response_model=schema,
        )


class TechnicalsSpecialist(BaseSpecialist):
    @property
    def prompt_file(self) -> str:
        return "specialist_technicals.md"

    @property
    def system_role(self) -> str:
        return "technical analysis specialist focused on price action, moving averages, RSI, and support/resistance levels"


class NewsSpecialist(BaseSpecialist):
    @property
    def prompt_file(self) -> str:
        return "specialist_news.md"

    @property
    def system_role(self) -> str:
        return "financial news analyst who identifies material headlines and assesses sentiment"


class OptionsFlowSpecialist(BaseSpecialist):
    @property
    def prompt_file(self) -> str:
        return "specialist_flow.md"

    @property
    def system_role(self) -> str:
        return "options flow analyst specializing in unusual activity, P/C ratios, IV skew, and OI concentration"


class MacroSpecialist(BaseSpecialist):
    @property
    def prompt_file(self) -> str:
        return "specialist_macro.md"

    @property
    def system_role(self) -> str:
        return "macro analyst who assesses economic context, catalysts, and market regime"
