"use client";

import { useSearchParams, useRouter } from "next/navigation";
import { useState, Suspense } from "react";
import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import ThesisCard from "@/components/research/ThesisCard";
import { usePositionResearch } from "@/lib/hooks";
import {
  formatCurrency,
  formatPnL,
  getPnLColor,
  formatDate,
  formatDateTime,
  daysToExpiry,
} from "@/lib/utils";
import type { PositionReview } from "@/lib/types";

function PositionDetail() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const id = searchParams.get("id") ? Number(searchParams.get("id")) : null;
  const { data, isLoading, error } = usePositionResearch(id);

  if (!id) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-2">
        <span className="text-text-secondary">No position ID specified</span>
        <button
          onClick={() => router.push("/")}
          className="text-sm text-accent hover:underline"
        >
          Back to Portfolio
        </button>
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-2">
        <span className="text-loss">Failed to load position</span>
        <span className="text-text-secondary text-sm">{error.message}</span>
      </div>
    );
  }

  if (isLoading || !data) {
    return (
      <div className="flex items-center justify-center h-64 text-text-secondary">
        Loading position...
      </div>
    );
  }

  const { position: p, recommendation: rec, thesis, reviews } = data;
  const unrealized = parseFloat(p.unrealized_pnl);
  const realized = parseFloat(p.realized_pnl);
  const isOpen = p.status === "open";
  // For closed positions, realized P&L is the final P&L; unrealized is stale
  const totalPnL = isOpen ? unrealized + realized : realized;
  const cost = parseFloat(p.cost_basis);
  const originalCost = cost + (isOpen ? realized : 0);
  const pnlPct = originalCost > 0 ? (totalPnL / originalCost) * 100 : cost > 0 ? (totalPnL / cost) * 100 : 0;
  const dte = daysToExpiry(p.expiry);

  return (
    <div className="flex flex-col gap-4 max-w-4xl">
      {/* Back nav */}
      <button
        onClick={() => router.push("/")}
        className="text-sm text-accent hover:underline self-start"
      >
        &larr; Back to Portfolio
      </button>

      {/* Position header */}
      <Card>
        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-xl font-bold">{p.ticker}</span>
              <Badge
                label={p.right.toUpperCase()}
                variant={p.right === "call" ? "profit" : "loss"}
              />
              <span className="text-lg">
                ${parseFloat(p.strike).toFixed(0)} exp{" "}
                {formatDate(p.expiry)}
              </span>
            </div>
            <Badge
              label={isOpen ? "Open" : "Closed"}
              variant={isOpen ? "accent" : "neutral"}
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm">
            <div>
              <div className="text-text-secondary text-xs">Qty</div>
              <div className="font-medium">{p.quantity}</div>
            </div>
            <div>
              <div className="text-text-secondary text-xs">Avg Cost</div>
              <div className="font-medium">{formatCurrency(p.avg_fill_price)}</div>
            </div>
            <div>
              <div className="text-text-secondary text-xs">{isOpen ? "Current" : "Cost Basis"}</div>
              <div className="font-medium">{isOpen ? formatCurrency(p.current_price) : formatCurrency(p.cost_basis)}</div>
            </div>
            <div>
              <div className="text-text-secondary text-xs">{isOpen ? "Total P&L" : "Realized P&L"}</div>
              <div className={`font-medium ${getPnLColor(totalPnL)}`}>
                {formatPnL(totalPnL)} ({pnlPct >= 0 ? "+" : ""}{pnlPct.toFixed(1)}%)
              </div>
            </div>
          </div>

          {isOpen && unrealized !== 0 && realized !== 0 && (
            <div className="flex gap-4 text-xs text-text-secondary">
              <span>
                Unrealized: <span className={getPnLColor(unrealized)}>{formatPnL(unrealized)}</span>
              </span>
              <span>
                Realized: <span className={getPnLColor(realized)}>{formatPnL(realized)}</span>
              </span>
            </div>
          )}

          <div className="flex gap-4 text-xs text-text-secondary">
            <span>Opened: {formatDateTime(p.opened_at)}</span>
            {isOpen && <span>DTE: {dte}d</span>}
            {!isOpen && p.closed_at && (
              <span>Closed: {formatDateTime(p.closed_at)}</span>
            )}
            {p.close_reason && <span>Reason: {p.close_reason}</span>}
          </div>
        </div>
      </Card>

      {/* Thesis */}
      {thesis && (
        <div>
          <h2 className="text-sm font-medium text-text-secondary mb-2">
            ORIGINAL THESIS
          </h2>
          <ThesisCard thesis={thesis} expanded />
        </div>
      )}

      {/* Recommendation */}
      {rec && <RecommendationCard rec={rec} />}

      {/* Review timeline */}
      {reviews.length > 0 && (
        <div id="reviews">
          <h2 className="text-sm font-medium text-text-secondary mb-2">
            REVIEW HISTORY ({reviews.length})
          </h2>
          <div className="flex flex-col gap-2">
            {reviews.map((r) => (
              <ReviewRow key={r.id} review={r} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export default function PositionDetailPage() {
  return (
    <Suspense
      fallback={
        <div className="flex items-center justify-center h-64 text-text-secondary">
          Loading position...
        </div>
      }
    >
      <PositionDetail />
    </Suspense>
  );
}

function RecommendationCard({ rec }: { rec: NonNullable<import("@/lib/types").PositionResearch["recommendation"]> }) {
  const exitTargets = Array.isArray(rec.exit_targets)
    ? rec.exit_targets
    : typeof rec.exit_targets === "string"
      ? (() => { try { return JSON.parse(rec.exit_targets); } catch { return []; } })()
      : [];

  return (
    <div>
      <h2 className="text-sm font-medium text-text-secondary mb-2">
        TRADE RECOMMENDATION
      </h2>
      <Card>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-sm">
          <div>
            <div className="text-text-secondary text-xs">Entry Range</div>
            <div className="font-medium">
              {formatCurrency(rec.entry_price_low)} - {formatCurrency(rec.entry_price_high)}
            </div>
          </div>
          <div>
            <div className="text-text-secondary text-xs">Size</div>
            <div className="font-medium">{formatCurrency(rec.position_size_usd)}</div>
          </div>
          <div>
            <div className="text-text-secondary text-xs">Stop Loss</div>
            <div className="font-medium text-loss">{rec.stop_loss || "—"}</div>
          </div>
          <div>
            <div className="text-text-secondary text-xs">Max Hold</div>
            <div className="font-medium">{rec.max_hold_days}d</div>
          </div>
        </div>
        {exitTargets.length > 0 && (
          <div className="mt-3 pt-3 border-t border-border/50">
            <div className="text-text-secondary text-xs mb-1">Exit Targets</div>
            <div className="flex flex-wrap gap-2">
              {exitTargets.map((t: string, i: number) => (
                <Badge key={i} label={t} variant="profit" />
              ))}
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}

/** Minimal markdown rendering for review reasoning (headers, bold, lists, paragraphs). */
function renderReviewMarkdown(text: string) {
  return text.split("\n\n").map((block, i) => {
    const trimmed = block.trim();
    if (!trimmed) return null;

    if (trimmed.startsWith("### ")) {
      return (
        <h4 key={i} className="text-xs font-semibold text-text-primary mt-3 mb-1">
          {trimmed.slice(4)}
        </h4>
      );
    }
    if (trimmed.startsWith("## ")) {
      return (
        <h3 key={i} className="text-sm font-semibold text-text-primary mt-3 mb-1">
          {trimmed.slice(3)}
        </h3>
      );
    }

    const lines = trimmed.split("\n");
    if (lines.every((l) => l.trimStart().startsWith("- "))) {
      return (
        <ul key={i} className="list-disc list-inside space-y-0.5 text-xs text-text-secondary">
          {lines.map((l, j) => (
            <li key={j}>{formatReviewInline(l.trimStart().slice(2))}</li>
          ))}
        </ul>
      );
    }

    return (
      <p key={i} className="text-xs text-text-secondary mt-1">
        {formatReviewInline(trimmed)}
      </p>
    );
  });
}

function formatReviewInline(text: string) {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, i) => {
    if (part.startsWith("**") && part.endsWith("**")) {
      return (
        <strong key={i} className="text-text-primary font-medium">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return part;
  });
}

function ReviewRow({ review }: { review: PositionReview }) {
  const [expanded, setExpanded] = useState(false);
  const isPostClose = review.review_type === "postclose";

  const actionVariant = (a: string) => {
    if (a === "hold") return "neutral" as const;
    if (a === "add") return "accent" as const;
    if (a === "close" || a === "reduce") return "loss" as const;
    return "neutral" as const;
  };

  return (
    <Card className="!p-3">
      <div
        className="flex items-center justify-between cursor-pointer"
        onClick={() => setExpanded((e) => !e)}
      >
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-xs text-text-secondary">
            {formatDateTime(review.created_at)}
          </span>
          {isPostClose && (
            <Badge label="POST-CLOSE" variant="accent" />
          )}
          <Badge
            label={review.recommended_action?.toUpperCase() || review.review_type}
            variant={actionVariant(review.recommended_action)}
          />
          {review.thesis_still_valid ? (
            <span className="text-xs text-profit">thesis valid</span>
          ) : (
            <span className="text-xs text-loss">thesis invalidated</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          {review.executed_status && (
            <Badge
              label={review.executed_status}
              variant={review.executed_status === "success" ? "profit" : "neutral"}
            />
          )}
          <span className="text-xs text-text-secondary">
            {expanded ? "\u25BE" : "\u25B8"}
          </span>
        </div>
      </div>

      {review.reasoning && (
        <div className={`mt-1.5 ${expanded ? "" : "line-clamp-3"}`}>
          {expanded ? (
            renderReviewMarkdown(review.reasoning)
          ) : (
            <p className="text-xs text-text-secondary line-clamp-3">
              {review.reasoning}
            </p>
          )}
        </div>
      )}

      {review.executed_at && review.recommended_action === "add" && (
        <div className="text-xs text-accent mt-1">
          Executed: {formatDateTime(review.executed_at)}
        </div>
      )}

      {expanded && review.review_research && (
        <div className="mt-2 p-2 bg-bg-primary rounded border border-border/50 text-xs text-text-secondary">
          <div className="text-xs font-medium text-text-primary mb-1">Research at time of review</div>
          {typeof review.review_research === "object" &&
          review.review_research !== null ? (
            <pre className="whitespace-pre-wrap">
              {JSON.stringify(review.review_research, null, 2)}
            </pre>
          ) : (
            String(review.review_research)
          )}
        </div>
      )}
    </Card>
  );
}
