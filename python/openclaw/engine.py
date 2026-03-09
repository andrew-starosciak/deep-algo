"""Workflow engine — sequential multi-agent execution with Pydantic validation.

Inspired by the Antfarm pattern: each agent gets a fresh LLM context window,
structured output validation at every gate, retry with escalation on failure.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)
from typing import Any, Callable

from pydantic import BaseModel

from openclaw.llm import LLMClient
from openclaw.notify import TelegramNotifier


class OnFail(str, Enum):
    RETRY = "retry"
    ESCALATE = "escalate"
    ABORT = "abort"


@dataclass
class StepDef:
    """One step in a workflow. Each step gets a fresh LLM context."""

    id: str
    agent: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    validate: Callable[[BaseModel], bool]
    max_retries: int = 2
    on_fail: OnFail = OnFail.ESCALATE
    model: str | None = None  # Per-step model override (e.g. claude-haiku-4-5-20251001)
    condition: Callable[[BaseModel], bool] | None = None  # Skip step if False


@dataclass
class WorkflowDef:
    """A complete workflow definition."""

    id: str
    name: str
    steps: list[StepDef] = field(default_factory=list)


@dataclass
class StepResult:
    """Result of executing a single step."""

    step_id: str
    agent: str
    attempt: int
    output: BaseModel | None
    passed_gate: bool
    duration_ms: int
    error: str | None = None


@dataclass
class WorkflowResult:
    """Complete result of a workflow run, including all intermediate outputs."""

    final_output: BaseModel
    step_outputs: dict[str, BaseModel]  # step_id -> output
    run_id: int
    aborted: bool = False
    abort_step: str | None = None
    abort_error: str | None = None


class WorkflowEngine:
    """Execute workflows as sequential agent steps with gating."""

    def __init__(
        self,
        db: Any,
        llm: LLMClient,
        notifier: TelegramNotifier | None = None,
    ):
        self.db = db
        self.llm = llm
        self.notifier = notifier
        self.agents: dict[str, Any] = {}  # name -> BaseAgent

    def register_agent(self, name: str, agent: Any) -> None:
        self.agents[name] = agent

    async def run(
        self,
        workflow: WorkflowDef,
        initial_input: BaseModel,
    ) -> WorkflowResult | None:
        """Execute a workflow end-to-end. Returns WorkflowResult or None if aborted."""
        run_id = await self.db.create_workflow_run(
            workflow_id=workflow.id,
            trigger="manual",
            input_data=initial_input.model_dump(),
        )

        context: BaseModel = initial_input
        all_results: list[StepResult] = []

        for step in workflow.steps:
            # Skip step if condition is not met
            if step.condition is not None and not step.condition(context):
                logger.info("Skipping step [%s]: condition not met", step.id)
                continue

            agent = self.agents.get(step.agent)
            if agent is None:
                raise ValueError(f"Agent '{step.agent}' not registered")

            result = await self._execute_step(run_id, step, agent, context)
            all_results.append(result)

            if result.passed_gate and result.output is not None:
                context = result.output
            else:
                # Step failed after all retries
                if step.on_fail == OnFail.ESCALATE and self.notifier:
                    # Include both the step output (why it failed) and
                    # the input context (what was being evaluated)
                    escalation_context = context.model_dump()
                    if result.output is not None:
                        escalation_context["_step_output"] = result.output.model_dump()
                    await self.notifier.escalate(
                        workflow_name=workflow.name,
                        step_id=step.id,
                        context=escalation_context,
                        error=result.error,
                    )
                await self.db.complete_workflow_run(run_id, status="failed")

                # Return aborted result so callers can access step_outputs
                step_outputs = {
                    r.step_id: r.output for r in all_results if r.output is not None
                }
                return WorkflowResult(
                    final_output=context,
                    step_outputs=step_outputs,
                    run_id=run_id,
                    aborted=True,
                    abort_step=step.id,
                    abort_error=result.error,
                )

        await self.db.complete_workflow_run(
            run_id,
            status="completed",
            result=context.model_dump(),
        )

        step_outputs = {
            r.step_id: r.output for r in all_results if r.output is not None
        }
        return WorkflowResult(
            final_output=context,
            step_outputs=step_outputs,
            run_id=run_id,
        )

    async def _execute_step(
        self,
        run_id: int,
        step: StepDef,
        agent: Any,
        context: BaseModel,
    ) -> StepResult:
        """Execute a single step with retries."""
        # Swap LLM instance for this step if model is overridden.
        # We replace the entire llm object (not mutate .model) to avoid
        # race conditions when multiple workflows run concurrently.
        original_llm = None
        if step.model and hasattr(agent, "llm"):
            original_llm = agent.llm
            agent.llm = LLMClient(model=step.model, timeout=original_llm.timeout)
            logger.info("Step [%s]: using model %s", step.id, step.model)

        # Determine which model is actually in use for logging
        model_used = step.model or (agent.llm.model if hasattr(agent, "llm") else None)

        try:
            return await self._execute_step_inner(run_id, step, agent, context, model_used)
        finally:
            if original_llm is not None:
                agent.llm = original_llm

    async def _execute_step_inner(
        self,
        run_id: int,
        step: StepDef,
        agent: Any,
        context: BaseModel,
        model_used: str | None = None,
    ) -> StepResult:
        """Inner retry loop for step execution."""
        last_result = None

        for attempt in range(step.max_retries + 1):
            start = time.monotonic()
            error = None

            try:
                output = await agent.execute(
                    step_id=step.id,
                    input_data=context,
                    output_schema=step.output_schema,
                )
                passed = step.validate(output)
                if not passed and output is not None:
                    # Surface why the gate rejected this output
                    dump = output.model_dump()
                    if reason := dump.get("rejection_reason"):
                        error = reason
                    else:
                        error = f"Gate failed: {dump}"
            except Exception as e:
                output = None
                passed = False
                error = str(e)
                logger.error("Step [%s] attempt %d error: %s", step.id, attempt, e, exc_info=True)

            duration_ms = int((time.monotonic() - start) * 1000)

            result = StepResult(
                step_id=step.id,
                agent=step.agent,
                attempt=attempt,
                output=output,
                passed_gate=passed,
                duration_ms=duration_ms,
                error=error,
            )

            await self.db.log_step(
                run_id=run_id,
                step_id=step.id,
                agent=step.agent,
                attempt=attempt,
                input_data=context.model_dump(),
                output_data=output.model_dump() if output else None,
                passed_gate=passed,
                duration_ms=duration_ms,
                model_used=model_used,
            )

            if passed:
                return result

            last_result = result

        return last_result or StepResult(
            step_id=step.id,
            agent=step.agent,
            attempt=step.max_retries,
            output=None,
            passed_gate=False,
            duration_ms=0,
            error="All retries exhausted",
        )
