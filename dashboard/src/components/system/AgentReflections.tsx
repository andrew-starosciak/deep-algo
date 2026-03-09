"use client";

import { useState } from "react";
import Card from "@/components/ui/Card";
import { formatDateTime } from "@/lib/utils";
import type { AgentReflection } from "@/lib/types";

const ROLE_COLORS: Record<string, string> = {
  analyst: "text-blue-400",
  critic: "text-purple-400",
  risk_checker: "text-yellow-400",
};

function parseLesson(reflection: string): string {
  try {
    const parsed = JSON.parse(reflection);
    return parsed.key_lesson ?? parsed.future_adjustment ?? reflection;
  } catch {
    return reflection.length > 200 ? reflection.slice(0, 200) + "..." : reflection;
  }
}

interface Props {
  reflections: AgentReflection[];
}

export default function AgentReflections({ reflections }: Props) {
  const [roleFilter, setRoleFilter] = useState<string | null>(null);

  const roles = Array.from(new Set(reflections.map((r) => r.agent_role)));
  const filtered = roleFilter
    ? reflections.filter((r) => r.agent_role === roleFilter)
    : reflections;

  return (
    <Card>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-sm font-semibold text-text-primary">
          Agent Reflections
        </h2>
        <div className="flex gap-2 text-xs">
          <button
            onClick={() => setRoleFilter(null)}
            className={`px-2 py-0.5 rounded ${!roleFilter ? "bg-accent/20 text-accent" : "text-text-secondary hover:text-text-primary"}`}
          >
            All ({reflections.length})
          </button>
          {roles.map((role) => (
            <button
              key={role}
              onClick={() => setRoleFilter(role)}
              className={`px-2 py-0.5 rounded ${roleFilter === role ? "bg-accent/20 text-accent" : "text-text-secondary hover:text-text-primary"}`}
            >
              {role} ({reflections.filter((r) => r.agent_role === role).length})
            </button>
          ))}
        </div>
      </div>

      {filtered.length === 0 ? (
        <div className="text-text-secondary text-sm text-center py-4">
          No reflections yet — they appear after positions close
        </div>
      ) : (
        <div className="space-y-2 max-h-80 overflow-y-auto">
          {filtered.map((r) => (
            <div
              key={r.id}
              className="flex gap-3 px-3 py-2 rounded bg-bg-hover/50 border border-border text-xs"
            >
              <div className="shrink-0 flex flex-col items-center gap-1 w-16">
                <span className={`font-medium ${ROLE_COLORS[r.agent_role] || "text-text-primary"}`}>
                  {r.agent_role}
                </span>
                {r.outcome_pnl && (
                  <span
                    className={`text-[10px] ${
                      parseFloat(r.outcome_pnl) > 0 ? "text-profit" : "text-loss"
                    }`}
                  >
                    ${parseFloat(r.outcome_pnl).toFixed(0)}
                  </span>
                )}
                {r.outcome_direction && (
                  <span
                    className={`text-[10px] px-1 rounded ${
                      r.outcome_direction === "win"
                        ? "bg-profit/20 text-profit"
                        : "bg-loss/20 text-loss"
                    }`}
                  >
                    {r.outcome_direction}
                  </span>
                )}
              </div>
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 mb-1">
                  {r.ticker && (
                    <span className="font-medium text-text-primary">{r.ticker}</span>
                  )}
                  <span className="text-text-secondary">
                    {formatDateTime(r.created_at)}
                  </span>
                </div>
                <div className="text-text-secondary leading-relaxed">
                  {parseLesson(r.reflection)}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
