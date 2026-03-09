"use client";

import { useState } from "react";
import Card from "@/components/ui/Card";
import { formatDateTime } from "@/lib/utils";
import type { WorkflowRunWithSteps, WorkflowStats, WorkflowStep } from "@/lib/types";

function StatusBadge({ status, failCategory }: { status: string; failCategory?: string | null }) {
  if (status === "failed" && failCategory === "filtered") {
    return (
      <span className="text-[10px] px-1.5 py-0.5 rounded font-medium bg-bg-hover text-text-secondary">
        filtered
      </span>
    );
  }
  if (status === "failed" && failCategory === "rejected") {
    return (
      <span className="text-[10px] px-1.5 py-0.5 rounded font-medium bg-yellow-500/20 text-yellow-500">
        rejected
      </span>
    );
  }
  const colors: Record<string, string> = {
    completed: "bg-profit/20 text-profit",
    running: "bg-accent/20 text-accent",
    failed: "bg-loss/20 text-loss",
  };
  return (
    <span
      className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${colors[status] || "bg-bg-hover text-text-secondary"}`}
    >
      {status}
    </span>
  );
}

function formatDuration(ms: number | null): string {
  if (ms === null) return "\u2014";
  if (ms < 1000) return `${ms}ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

function modelShortName(model: string | null): string | null {
  if (!model) return null;
  if (model.includes("haiku")) return "haiku";
  if (model.includes("sonnet")) return "sonnet";
  if (model.includes("opus")) return "opus";
  return model.split("-").pop() || model;
}

function StepBar({ step }: { step: WorkflowStep }) {
  const model = modelShortName(step.model_used ?? null);
  return (
    <div>
      <div className="flex items-center gap-2 text-xs py-1">
        <span className={`w-3 h-3 rounded-full shrink-0 ${step.passed_gate ? "bg-profit" : "bg-loss"}`} />
        <span className="text-text-primary font-medium w-24 shrink-0">{step.step_id}</span>
        <span className="text-text-secondary w-24 shrink-0">{step.agent}</span>
        {model && (
          <span className={`text-[10px] px-1.5 py-0.5 rounded shrink-0 ${
            model === "sonnet" ? "bg-purple-500/20 text-purple-400" : "bg-blue-500/20 text-blue-400"
          }`}>
            {model}
          </span>
        )}
        <div className="flex-1 h-1.5 bg-bg-hover rounded-full overflow-hidden">
          <div
            className={`h-full rounded-full ${step.passed_gate ? "bg-profit/60" : "bg-loss/60"}`}
            style={{ width: `${Math.min((step.duration_ms / 30000) * 100, 100)}%` }}
          />
        </div>
        <span className="text-text-secondary w-12 text-right shrink-0">
          {formatDuration(step.duration_ms)}
        </span>
        {step.attempt > 0 && (
          <span className="text-[10px] text-loss">retry {step.attempt}</span>
        )}
      </div>
      {step.failure_reason && (
        <div className="ml-5 pl-4 pb-1 text-[11px] text-yellow-500 border-l-2 border-yellow-500/30">
          {step.failure_reason}
        </div>
      )}
    </div>
  );
}

interface Props {
  runs: WorkflowRunWithSteps[];
  stats: WorkflowStats;
}

export default function WorkflowRuns({ runs, stats }: Props) {
  const [expanded, setExpanded] = useState<number | null>(null);
  const [hideFiltered, setHideFiltered] = useState(true);

  const visibleRuns = hideFiltered
    ? runs.filter((r) => r.fail_category !== "filtered")
    : runs;

  const filteredCount = runs.filter((r) => r.fail_category === "filtered").length;
  const rejectedCount = runs.filter((r) => r.fail_category === "rejected").length;

  return (
    <Card>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-sm font-semibold text-text-primary">
          Recent Workflow Runs
        </h2>
        <div className="flex gap-3 text-xs text-text-secondary">
          <span>{stats.total_runs} total</span>
          <span className="text-profit">{stats.completed} ok</span>
          {rejectedCount > 0 && (
            <span className="text-yellow-500">{rejectedCount} rejected</span>
          )}
          {filteredCount > 0 && (
            <button
              onClick={() => setHideFiltered(!hideFiltered)}
              className="text-text-secondary hover:text-text-primary transition-colors"
            >
              {filteredCount} filtered {hideFiltered ? "(show)" : "(hide)"}
            </button>
          )}
          <span>avg {formatDuration(stats.avg_duration_ms)}</span>
          <span>{stats.runs_today} today</span>
        </div>
      </div>
      <div className="space-y-1">
        {visibleRuns.length === 0 && (
          <div className="text-text-secondary text-sm text-center py-4">
            No workflow runs yet
          </div>
        )}
        {visibleRuns.map((run) => (
          <div key={run.id} className={run.fail_category === "filtered" ? "opacity-50" : ""}>
            <button
              onClick={() => setExpanded(expanded === run.id ? null : run.id)}
              className="w-full flex items-center gap-3 px-3 py-2 rounded hover:bg-bg-hover text-sm text-left"
            >
              <span className="text-text-primary font-medium w-32 shrink-0 truncate">
                {run.workflow_id}
              </span>
              <span className="text-text-secondary text-xs w-16 shrink-0">
                {run.trigger}
              </span>
              <StatusBadge status={run.status} failCategory={run.fail_category} />
              <span className="text-text-secondary text-xs flex-1 text-right">
                {formatDuration(run.duration_ms)}
              </span>
              <span className="text-text-secondary text-xs w-32 text-right shrink-0">
                {run.started_at ? formatDateTime(run.started_at) : "\u2014"}
              </span>
              <span className="text-text-secondary text-xs w-4">
                {expanded === run.id ? "\u25B4" : "\u25BE"}
              </span>
            </button>
            {expanded === run.id && run.steps.length > 0 && (
              <div className="ml-6 mr-3 mb-2 pl-3 border-l border-border">
                {run.steps.map((step, i) => (
                  <StepBar key={i} step={step} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
}
