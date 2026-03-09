"""Per-role reflection generator — extracts lessons from closed positions."""

from __future__ import annotations

import json
import logging
import re

from openclaw.llm import LLMClient

logger = logging.getLogger(__name__)

REFLECTION_PROMPT = """\
You are reviewing the outcome of a trade to extract lessons for the {role} role.

## Original {role} output for this trade
{step_output}

## Outcome
- Realized P&L: ${pnl}
- Direction: {direction}
- Close reason: {close_reason}

## Your task

As the {role}, reflect on what happened. Produce a JSON object with these fields:
- key_lesson: One sentence — the most important takeaway for future trades
- what_worked: What the {role} got right (or "nothing" if a loss)
- what_missed: What the {role} missed or should have caught
- future_adjustment: Specific change to apply next time (e.g. "weight IV rank higher when > 70")

IMPORTANT: Respond with ONLY valid JSON (no markdown code fences, no extra text).
"""

ROLE_TO_STEP = {
    "analyst": "evaluate",
    "critic": "critique",
    "risk_checker": "verify",
}


def _extract_json(text: str) -> str:
    """Extract JSON from text, handling markdown code fences."""
    text = text.strip()
    if text.startswith("```"):
        match = re.search(r'```(?:json)?\s*\n(.*?)\n```', text, re.DOTALL)
        if match:
            return match.group(1).strip()
        lines = text.split('\n')
        if len(lines) >= 3:
            return '\n'.join(lines[1:-1]).strip()
    return text


class ReflectionGenerator:
    """Generate per-agent reflections when positions close."""

    def __init__(self, db, llm: LLMClient | None = None):
        self.db = db
        self.llm = llm or LLMClient(model="claude-haiku-4-5-20251001")

    async def generate_reflections_for_thesis(
        self,
        thesis_id: int,
        realized_pnl: float,
        close_reason: str,
    ) -> list[dict]:
        """Generate reflections for each agent role involved in a thesis."""
        # Skip if reflections already exist
        if await self.db.has_reflections_for_thesis(thesis_id):
            logger.debug("Reflections already exist for thesis %d", thesis_id)
            return []

        direction = "win" if realized_pnl > 0 else "loss"

        # Find the workflow run for this thesis via repository method
        run_id = await self.db.get_thesis_run_id(thesis_id)
        if run_id is None:
            logger.warning("Thesis %d not found", thesis_id)
            return []

        # Fetch step outputs for each role
        results = []
        for role, step_id in ROLE_TO_STEP.items():
            step_output = await self.db.get_step_output(run_id, step_id)
            if not step_output:
                continue

            # Truncate long outputs
            step_output = step_output[:3000]

            try:
                prompt = REFLECTION_PROMPT.format(
                    role=role,
                    step_output=step_output,
                    pnl=f"{realized_pnl:+.2f}",
                    direction=direction,
                    close_reason=close_reason,
                )
                text = await self.llm.text_output(prompt)
                reflection_text = _extract_json(text)

                # Parse and re-serialize to validate JSON and extract key_lesson
                try:
                    parsed = json.loads(reflection_text)
                    reflection_text = json.dumps(parsed)
                except json.JSONDecodeError:
                    pass  # Store raw text if not valid JSON

                await self.db.save_agent_reflection(
                    thesis_id=thesis_id,
                    agent_role=role,
                    reflection=reflection_text,
                    outcome_pnl=realized_pnl,
                    outcome_direction=direction,
                )
                results.append({"role": role, "reflection": reflection_text})
                logger.info(
                    "Generated %s reflection for thesis %d (%s)",
                    role, thesis_id, direction,
                )
            except Exception:
                logger.warning(
                    "Failed to generate %s reflection for thesis %d",
                    role, thesis_id, exc_info=True,
                )

        return results
