"use client";

import Card from "@/components/ui/Card";
import Badge from "@/components/ui/Badge";
import { formatDate, formatDateTime } from "@/lib/utils";
import type { TickerReview } from "@/lib/types";

const actionVariant = (a: string) => {
  if (a === "hold") return "neutral" as const;
  if (a === "add") return "accent" as const;
  if (a === "close" || a === "reduce") return "loss" as const;
  return "neutral" as const;
};

interface Props {
  review: TickerReview;
  expanded?: boolean;
  showTicker?: boolean;
}

export default function ReviewCard({
  review,
  expanded = false,
  showTicker = false,
}: Props) {
  return (
    <Card className="!p-3">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 flex-wrap">
          {showTicker && (
            <span className="text-sm font-bold">{review.ticker}</span>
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
          <span className="text-xs text-text-secondary">
            {review.right?.toUpperCase()} ${parseFloat(review.strike).toFixed(0)}{" "}
            {formatDate(review.expiry)} &middot; qty {review.quantity}
          </span>
        </div>
        <span className="text-xs text-text-secondary whitespace-nowrap ml-2">
          {formatDateTime(review.created_at)}
        </span>
      </div>

      {/* Reasoning */}
      {review.reasoning && (
        <p
          className={`text-xs text-text-secondary mt-1.5 ${expanded ? "" : "line-clamp-2"}`}
        >
          {review.reasoning}
        </p>
      )}

      {/* Execution status */}
      {review.executed_status && (
        <div className="mt-1">
          <Badge
            label={review.executed_status}
            variant={review.executed_status === "success" ? "profit" : "neutral"}
          />
        </div>
      )}
    </Card>
  );
}
