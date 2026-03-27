"use client";

import { useState } from "react";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import ScoreGauge from "./ScoreGauge";
import ResearchContext from "./ResearchContext";
import { formatDateTime, formatDate } from "@/lib/utils";
import type { Thesis } from "@/lib/types";

const DEFAULT_WEIGHTS: Record<string, number> = {
  information_edge: 0.20,
  volatility_pricing: 0.15,
  technical_alignment: 0.15,
  catalyst_clarity: 0.20,
  options_positioning: 0.15,
  timing_edge: 0.15,
};

function isCustomWeights(weights: Record<string, number>): boolean {
  return Object.entries(DEFAULT_WEIGHTS).some(
    ([k, v]) => Math.abs((weights[k] ?? v) - v) > 0.005
  );
}

interface Props {
  thesis: Thesis;
  expanded?: boolean;
}

export default function ThesisCard({ thesis, expanded: initialExpanded = false }: Props) {
  const [expanded, setExpanded] = useState(initialExpanded);
  const dirVariant =
    thesis.direction === "bullish"
      ? ("profit" as const)
      : thesis.direction === "bearish"
        ? ("loss" as const)
        : ("neutral" as const);

  const scores =
    typeof thesis.scores === "string"
      ? JSON.parse(thesis.scores)
      : thesis.scores;
  const catalyst = (
    typeof thesis.catalyst === "string"
      ? JSON.parse(thesis.catalyst)
      : thesis.catalyst
  ) as Record<string, string | number> | null;
  const risks = Array.isArray(thesis.risks)
    ? thesis.risks
    : typeof thesis.risks === "string"
      ? JSON.parse(thesis.risks)
      : [];
  const evidence = Array.isArray(thesis.supporting_evidence)
    ? thesis.supporting_evidence
    : typeof thesis.supporting_evidence === "string"
      ? JSON.parse(thesis.supporting_evidence)
      : [];

  const statusVariant =
    thesis.status === "approved"
      ? ("profit" as const)
      : thesis.status === "rejected"
        ? ("loss" as const)
        : ("neutral" as const);

  const isDenied = thesis.status === "filtered" || thesis.status === "rejected";

  // ATR multiple — check scores object (from ThesisScore.atr_multiple serialized into scores JSONB)
  const atrMultiple = typeof scores?.atr_multiple === "number" ? scores.atr_multiple : 0;

  return (
    <Card className={isDenied ? "opacity-70" : undefined}>
      {/* Header — clickable to toggle */}
      <div
        className="flex items-center justify-between mb-3 cursor-pointer"
        onClick={() => setExpanded((e) => !e)}
      >
        <div className="flex items-center gap-2">
          <span className="font-bold text-lg">{thesis.ticker}</span>
          <Badge label={thesis.direction} variant={dirVariant} />
          {thesis.status && thesis.status !== "approved" && (
            <Badge
              label={thesis.status === "filtered" ? "Filtered" : "Rejected"}
              variant={statusVariant}
            />
          )}
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-text-secondary">
            {formatDateTime(thesis.created_at)}
          </span>
          <span className="text-xs text-text-secondary">
            {expanded ? "▾" : "▸"}
          </span>
        </div>
      </div>

      {/* Rejection reason banner */}
      {isDenied && thesis.rejection_reason && (
        <div className="bg-loss/10 border border-loss/20 rounded px-3 py-1.5 mb-3 text-xs text-loss">
          {thesis.rejection_reason}
        </div>
      )}

      {/* Scores */}
      <div className="flex flex-wrap gap-4 mb-3">
        <ScoreGauge score={thesis.overall_score} label="Overall" />
        {scores &&
          typeof scores === "object" &&
          Object.entries(scores)
            .filter(([k]) => k !== "overall" && k !== "weights_used" && k !== "risk_reward_ratio" && k !== "atr_multiple")
            .map(([k, v]) => (
              <ScoreGauge
                key={k}
                score={v as number}
                label={k.replace(/_/g, " ")}
              />
            ))}
      </div>

      {/* Custom weights indicator */}
      {scores?.weights_used && typeof scores.weights_used === "object" && (
        <div className="text-xs text-text-secondary mb-3">
          {isCustomWeights(scores.weights_used as Record<string, number>)
            ? (
              <span>
                Custom weights:{" "}
                {Object.entries(scores.weights_used as Record<string, number>)
                  .map(([k, v]) => `${k.replace(/_/g, " ")} ${Math.round((v as number) * 100)}%`)
                  .join(", ")}
              </span>
            )
            : <span className="text-text-secondary/60">Default weights</span>}
        </div>
      )}

      {/* Thesis text */}
      <p
        className={`text-sm text-text-secondary mb-3 ${expanded ? "" : "line-clamp-4"}`}
      >
        {thesis.thesis_text}
      </p>

      {/* Catalyst */}
      {catalyst && typeof catalyst === "object" && (
        <div className="bg-bg-primary rounded px-3 py-2 mb-3 border border-border/50">
          <div className="flex items-center gap-2 text-xs mb-1">
            <span className="text-accent font-medium uppercase">
              {catalyst.type as string}
            </span>
            <span className="text-text-secondary">
              {formatDate(
                catalyst.date as string
              )}
            </span>
            {catalyst.days_until && (
              <span className="text-text-secondary">
                ({catalyst.days_until as number}d
                away)
              </span>
            )}
          </div>
          <p className="text-xs text-text-secondary">
            {catalyst.description as string}
          </p>
          {catalyst.expected_move_pct != null && (
            <div className="flex items-center gap-2 mt-1 text-xs">
              <span className="text-text-secondary">
                Expected move: {catalyst.expected_move_pct as number}%
              </span>
              {atrMultiple > 0 && (
                <span
                  className={
                    atrMultiple >= 1.5
                      ? "text-profit font-medium"
                      : atrMultiple >= 1.0
                        ? "text-yellow-500"
                        : "text-loss"
                  }
                >
                  ({atrMultiple.toFixed(1)}x ATR)
                </span>
              )}
            </div>
          )}
          {catalyst.expected_move_pct == null && atrMultiple > 0 && (
            <div className="flex items-center gap-2 mt-1 text-xs">
              <span
                className={
                  atrMultiple >= 1.5
                    ? "text-profit font-medium"
                    : atrMultiple >= 1.0
                      ? "text-yellow-500"
                      : "text-loss"
                }
              >
                {atrMultiple.toFixed(1)}x ATR
              </span>
            </div>
          )}
        </div>
      )}

      {/* Evidence + Risks */}
      {expanded && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {(evidence as string[]).length > 0 && (
            <div>
              <div className="text-xs font-medium text-profit mb-1">
                Bull Case
              </div>
              <ul className="space-y-1">
                {(evidence as string[]).map((e, i) => (
                  <li
                    key={i}
                    className="text-xs text-text-secondary pl-2 border-l border-profit/30"
                  >
                    {e}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(risks as string[]).length > 0 && (
            <div>
              <div className="text-xs font-medium text-loss mb-1">Risks</div>
              <ul className="space-y-1">
                {(risks as string[]).map((r, i) => (
                  <li
                    key={i}
                    className="text-xs text-text-secondary pl-2 border-l border-loss/30"
                  >
                    {r}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* Research Context */}
      {expanded && thesis.research_summary?.technicals && (
        <div className="mt-3">
          <ResearchContext research={thesis.research_summary} />
        </div>
      )}

      {/* Analyst & Critic Reasoning */}
      {expanded && (thesis.analyst_reasoning || thesis.critic_reasoning) && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mt-3 pt-3 border-t border-border/50">
          {thesis.analyst_reasoning && (
            <div>
              <div className="text-xs font-medium text-accent mb-1">
                Analyst Reasoning
              </div>
              <p className="text-xs text-text-secondary">
                {thesis.analyst_reasoning}
              </p>
            </div>
          )}
          {thesis.critic_reasoning && (
            <div>
              <div className="text-xs font-medium text-yellow-500 mb-1">
                Critic Counter-Case
              </div>
              <p className="text-xs text-text-secondary">
                {thesis.critic_reasoning}
              </p>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
