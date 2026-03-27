"use client";

import Badge from "@/components/ui/Badge";
import type { ResearchSummaryData } from "@/lib/types";

interface Props {
  research: ResearchSummaryData;
}

function adxLabel(adx: number): { text: string; variant: "profit" | "loss" | "neutral" | "accent" } {
  if (adx >= 40) return { text: "Strong Trend", variant: "profit" };
  if (adx >= 25) return { text: "Trending", variant: "accent" };
  if (adx >= 20) return { text: "Weak Trend", variant: "neutral" };
  return { text: "No Trend", variant: "loss" };
}

function trendMaturity(adx: number, durationDays: number): string {
  if (adx < 20) return "No trend";
  if (durationDays <= 3) return "Early";
  if (durationDays <= 14 && adx < 40) return "Developing";
  if (adx >= 40 && durationDays > 20) return "Exhaustion risk";
  return "Established";
}

export default function ResearchContext({ research }: Props) {
  const tech = research.technicals;
  if (!tech) return null;

  const adxInfo = adxLabel(tech.adx);
  const atrPct = tech.price > 0 ? ((tech.atr / tech.price) * 100).toFixed(2) : "0.00";
  const maturity = trendMaturity(tech.adx, tech.trend_duration_days);

  const weeklyVariant =
    tech.weekly_trend === "bullish"
      ? ("profit" as const)
      : tech.weekly_trend === "bearish"
        ? ("loss" as const)
        : ("neutral" as const);

  return (
    <div className="bg-bg-primary rounded px-3 py-2 border border-border/30">
      <div className="text-xs font-medium mb-2 text-text-secondary">Research Context</div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
        {/* ADX */}
        <div>
          <div className="text-text-secondary">ADX</div>
          <div className="font-mono">{tech.adx.toFixed(1)}</div>
          <Badge label={adxInfo.text} variant={adxInfo.variant} />
        </div>

        {/* ATR */}
        <div>
          <div className="text-text-secondary">ATR</div>
          <div className="font-mono">
            {tech.atr.toFixed(2)}{" "}
            <span className="text-text-secondary">({atrPct}%)</span>
          </div>
        </div>

        {/* Trend Duration */}
        <div>
          <div className="text-text-secondary">Trend Duration</div>
          <div className="font-mono">{tech.trend_duration_days}d</div>
          <span className="text-text-secondary">{maturity}</span>
        </div>

        {/* Weekly Trend */}
        <div>
          <div className="text-text-secondary">Weekly Trend</div>
          <Badge label={tech.weekly_trend.toUpperCase()} variant={weeklyVariant} />
        </div>
      </div>

      {/* Key observations */}
      {research.key_observations && research.key_observations.length > 0 && (
        <div className="mt-2 pt-2 border-t border-border/30">
          <div className="text-text-secondary text-xs mb-1">Key Observations</div>
          <ul className="space-y-0.5">
            {research.key_observations.map((obs, i) => (
              <li key={i} className="text-xs text-text-secondary pl-2 border-l border-accent/30">
                {obs}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
