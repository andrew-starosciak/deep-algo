"""In-memory database for testing workflows without Postgres.

Implements the same interface as db.repositories.Database so the workflow
engine doesn't know the difference.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


class MemoryDatabase:
    """In-memory store that satisfies the Database interface."""

    def __init__(self):
        self._run_counter = 0
        self._step_counter = 0
        self._thesis_counter = 0
        self._rec_counter = 0
        self.workflow_runs: dict[int, dict] = {}
        self.step_logs: list[dict] = []
        self.theses: dict[int, dict] = {}
        self.recommendations: dict[int, dict] = {}
        self.positions: list[dict] = []

    async def create_workflow_run(
        self, workflow_id: str, trigger: str, input_data: dict
    ) -> int:
        self._run_counter += 1
        run_id = self._run_counter
        self.workflow_runs[run_id] = {
            "id": run_id,
            "workflow_id": workflow_id,
            "trigger": trigger,
            "input": input_data,
            "status": "running",
            "result": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "completed_at": None,
        }
        logger.debug("Created workflow run %d for %s", run_id, workflow_id)
        return run_id

    async def complete_workflow_run(
        self, run_id: int, status: str = "completed", result: dict | None = None
    ):
        if run_id in self.workflow_runs:
            self.workflow_runs[run_id]["status"] = status
            self.workflow_runs[run_id]["result"] = result
            self.workflow_runs[run_id]["completed_at"] = datetime.now(timezone.utc).isoformat()
        logger.debug("Completed workflow run %d: %s", run_id, status)

    async def log_step(
        self,
        run_id: int,
        step_id: str,
        agent: str,
        attempt: int,
        input_data: dict,
        output_data: dict | None,
        passed_gate: bool,
        duration_ms: int,
        model_used: str | None = None,
    ):
        self._step_counter += 1
        entry = {
            "id": self._step_counter,
            "run_id": run_id,
            "step_id": step_id,
            "agent": agent,
            "attempt": attempt,
            "passed_gate": passed_gate,
            "duration_ms": duration_ms,
            "model_used": model_used,
        }
        self.step_logs.append(entry)

        status = "PASS" if passed_gate else "FAIL"
        logger.info(
            "  Step [%s] agent=%s attempt=%d %s (%dms)",
            step_id, agent, attempt, status, duration_ms,
        )

    async def save_research_summary(
        self, run_id: int, ticker: str, mode: str, summary: dict, opportunity_score: int
    ) -> int:
        logger.debug("save_research_summary (in-memory noop) for %s", ticker)
        return 0

    async def get_thesis_history_with_outcomes(
        self, ticker: str, limit: int = 5
    ) -> list[dict]:
        return []

    async def get_thesis_id_for_position(self, position_id: int) -> int | None:
        return None

    async def update_thesis_outcome(
        self, thesis_id: int, realized_pnl: Any, close_reason: str, position_id: int
    ):
        pass

    async def save_agent_reflection(
        self, thesis_id, agent_role, reflection, outcome_pnl, outcome_direction
    ) -> int:
        return 0

    async def get_agent_reflections(
        self, agent_role: str, ticker: str | None = None, limit: int = 10
    ) -> list[dict]:
        return []

    async def has_reflections_for_thesis(self, thesis_id: int) -> bool:
        return False

    async def get_all_reflections(self, role: str | None = None, limit: int = 30) -> list[dict]:
        return []

    async def get_reflection_count(self) -> int:
        return 0

    async def find_position_by_con_id(
        self, con_id: int, account_type: str | None = None,
    ) -> dict | None:
        return None

    async def update_position_timestamps(
        self, position_id: int, opened_at=None, closed_at=None,
    ):
        pass

    async def get_thesis_run_id(self, thesis_id: int) -> int | None:
        return None

    async def get_step_output(self, run_id: int, step_id: str) -> str | None:
        return None

    async def get_research_memory_stats(self) -> dict:
        return {
            "total_research": 0, "total_theses": 0, "theses_with_outcome": 0,
            "winning_theses": 0, "losing_theses": 0, "total_outcome_pnl": 0,
            "tickers_analyzed": 0, "total_recommendations": 0,
            "approved_recommendations": 0, "filled_recommendations": 0,
        }

    async def save_thesis(
        self, run_id: int, thesis_data: dict,
        status: str = "active", rejection_reason: str | None = None,
    ) -> int:
        self._thesis_counter += 1
        tid = self._thesis_counter
        self.theses[tid] = {
            "id": tid, "run_id": run_id, "data": thesis_data,
            "status": status, "rejection_reason": rejection_reason,
        }
        return tid

    async def save_recommendation(
        self, thesis_id: int, run_id: int, rec_data: dict,
    ) -> int:
        self._rec_counter += 1
        rid = self._rec_counter
        self.recommendations[rid] = {
            "id": rid, "thesis_id": thesis_id, "run_id": run_id,
            "data": rec_data, "status": "pending_review",
        }
        return rid

    async def get_watchlist(self) -> list[dict]:
        return []

    async def get_open_positions(self, account_type: str | None = None) -> list[dict]:
        return [p for p in self.positions if p.get("status") == "open"]

    async def get_approved_recommendations(self) -> list[dict]:
        return [
            r for r in self.recommendations.values()
            if r["status"] == "approved"
        ]

    async def get_pending_recommendations(self) -> list[dict]:
        return [
            r for r in self.recommendations.values()
            if r["status"] == "pending_review"
        ]
