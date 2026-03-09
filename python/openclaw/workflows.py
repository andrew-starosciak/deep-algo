"""Workflow definitions — concrete step pipelines for each trading workflow."""

from __future__ import annotations

from openclaw.engine import OnFail, StepDef, WorkflowDef
from schemas.research import ResearchRequest, ResearchSummary
from schemas.review import PositionReview
from schemas.risk import RiskVerification
from schemas.thesis import Thesis


def trade_thesis_workflow() -> WorkflowDef:
    """Research → Score thesis → Critique → [Edge critique] → Verify risk."""
    return WorkflowDef(
        id="trade-thesis",
        name="Options Trade Thesis",
        steps=[
            StepDef(
                id="research",
                agent="researcher",
                input_schema=ResearchRequest,
                output_schema=ResearchSummary,
                validate=lambda r: r.opportunity_score >= 3,
                max_retries=1,
                on_fail=OnFail.ABORT,
                model="claude-haiku-4-5-20251001",  # Data synthesis — cheap
            ),
            StepDef(
                id="evaluate",
                agent="analyst",
                input_schema=ResearchSummary,
                output_schema=Thesis,
                validate=lambda t: t.scores.overall >= 6.0,
                max_retries=1,
                on_fail=OnFail.ABORT,
                model="claude-sonnet-4-5-20250929",  # Bull/bear debate + scoring
            ),
            StepDef(
                id="critique",
                agent="critic",
                input_schema=Thesis,
                output_schema=Thesis,
                validate=lambda t: t.scores.overall >= 6.0,
                max_retries=0,
                on_fail=OnFail.ABORT,
                model="claude-sonnet-4-5-20250929",  # Adversarial reasoning
            ),
            StepDef(
                id="critique_deep",
                agent="critic_edge",
                input_schema=Thesis,
                output_schema=Thesis,
                validate=lambda t: t.scores.overall >= 6.0,
                max_retries=0,
                on_fail=OnFail.ABORT,
                model="claude-sonnet-4-5-20250929",
                condition=lambda t: hasattr(t, "scores") and t.scores.overall >= 7.5,
            ),
            StepDef(
                id="verify",
                agent="risk_checker",
                input_schema=Thesis,
                output_schema=RiskVerification,
                validate=lambda r: r.approved and r.position_size_pct <= 2.0,
                max_retries=1,
                on_fail=OnFail.ESCALATE,
                model="claude-haiku-4-5-20251001",  # Mostly deterministic rules
            ),
        ],
    )


def position_review_workflow() -> WorkflowDef:
    """Research fresh data → Review position against thesis."""
    return WorkflowDef(
        id="position-review",
        name="Position Review",
        steps=[
            StepDef(
                id="research",
                agent="researcher",
                input_schema=ResearchRequest,
                output_schema=ResearchSummary,
                validate=lambda r: True,  # Always pass — we want fresh data regardless
                max_retries=1,
                on_fail=OnFail.ABORT,
                model="claude-haiku-4-5-20251001",  # Data synthesis — cheap
            ),
            StepDef(
                id="review",
                agent="reviewer",
                input_schema=ResearchSummary,
                output_schema=PositionReview,
                validate=lambda r: True,  # Always record the review
                max_retries=1,
                on_fail=OnFail.ESCALATE,
                model="claude-sonnet-4-5-20250929",  # Decision tree + regime
            ),
        ],
    )


WORKFLOWS: dict[str, WorkflowDef] = {
    "trade-thesis": trade_thesis_workflow(),
    "position-review": position_review_workflow(),
}


def get_workflow(name: str) -> WorkflowDef:
    """Look up a workflow by name."""
    wf = WORKFLOWS.get(name)
    if wf is None:
        available = ", ".join(WORKFLOWS.keys())
        raise ValueError(f"Unknown workflow '{name}'. Available: {available}")
    return wf
